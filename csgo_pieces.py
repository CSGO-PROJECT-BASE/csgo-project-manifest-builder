"""Valve's files under another name or lying loose (28 Dec 2026).

csgo_base.py knows a CS:GO file in its own place. The same content can also lie
somewhere else in a release: the parts of Dust II (they are inside Valve's own
map), the launcher's map pictures, small models for stickers. the owner's rule: what
is exactly Valve's comes only from Steam. So here content is compared, wherever
it lies, also with everything inside Valve's packs and maps.

What a found file gets in the update list:
    "from_csgo": true    never uploaded, and the installer never asks us for it
    "made_from": [{"file": "csgo/maps/de_dust2.bsp", "at": 123, "size": 456}]
                         where the installer cuts it out of CS:GO (parts in order)
    "only_if_there": true
                         the Dust II parts: the map holds the same, so nobody gets
                         them new. They stay on the list, as every installer
                         deletes what is no longer on it from players' PCs.

csgo_pieces.json.gz lists the inside of the packs and maps by checksum and size.
It is made from an untouched CS:GO, together with csgo_files.json:

    python csgo_pieces.py "<folder with the original CS:GO>"
    python csgo_pieces.py "<CS:GO>" "<manifest.json>"     proves every recipe in a list
"""
import gzip
import hashlib
import io
import json
import os
import struct
import sys
import zipfile
import zlib

import csgo_base

LIST_NAME = "csgo_pieces.json.gz"
LEFT_OUT = "csgo/maps/de_dust2.bsp"          # everything cut out of this map ...
LEFT_OUT_FOLDER = "csgo/maps/mapvpk/de_dust2/"  # ... and all Valve content in here


def list_path() -> str:
    return csgo_base.beside(LIST_NAME)


def load(path: str = None) -> dict:
    path = path or list_path()
    if not os.path.isfile(path):
        raise RuntimeError("%s is not there. Without it Valve's files could be uploaded, so the release stops. "
                           "See csgo_pieces.py." % LIST_NAME)
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        if not data["files"] or not data["pieces"]:
            raise ValueError("it is empty")
    except (OSError, EOFError, ValueError, KeyError, TypeError) as problem:
        raise RuntimeError("%s is damaged (%s). Make it again with csgo_pieces.py." % (LIST_NAME, problem))
    return data


def crc_of(path: str) -> int:
    value = 0
    with open(path, "rb") as f:
        while True:
            piece = f.read(1024 * 1024)
            if not piece:
                return value
            value = zlib.crc32(piece, value)


def is_left_out(place: str, parts: list) -> bool:
    return parts[0]["file"] == LEFT_OUT or place.startswith(LEFT_OUT_FOLDER)


def find(manifest_files: list, places: list, originals: dict, data: dict) -> list:
    """Marks Valve's content that lies in another place. `places`: the real file of
    each entry. Gives back the names nobody can make out of CS:GO."""
    whole = {}
    for name, digest in originals.items():
        whole.setdefault(digest, name)
    sizes = {int(key.split(":")[1]) for key in data["pieces"]}
    stuck = []
    for entry, real in zip(manifest_files, places):
        entry.pop("made_from", None)
        entry.pop("only_if_there", None)
        if entry.get("from_csgo") or entry["size"] == 0:
            continue
        parts = None
        if entry["sha256"] in whole:
            parts = [{"file": whole[entry["sha256"]], "at": 0, "size": entry["size"]}]
        elif entry["size"] in sizes:
            found = data["pieces"].get("%08x:%d" % (crc_of(real), entry["size"]))
            if found is None:
                continue
            if not found:
                stuck.append(entry["path"])
                continue
            parts = [{"file": data["files"][at[0]], "at": at[1], "size": at[2]} for at in found]
            if is_left_out(entry["path"].replace("\\", "/").lower(), parts):
                entry["only_if_there"] = True
        if parts:
            entry["from_csgo"] = True
            entry["made_from"] = parts
    return stuck


def pack_inside(path: str):
    """checksum, size, parts as (number of the pack or None for the index itself, at, size)."""
    with open(path, "rb") as f:
        data = f.read()
    _, version, tree = struct.unpack_from("<III", data, 0)
    head = 28 if version == 2 else 12
    at = head

    def word():
        nonlocal at
        end = data.index(b"\0", at)
        text = data[at:end]
        at = end + 1
        return text

    while word():
        while word():
            while word():
                crc, preload, pack, offset, length, _ = struct.unpack_from("<IHHIIH", data, at)
                at += 18
                parts = []
                if preload:
                    parts.append((None, at, preload))
                    at += preload
                if length:
                    parts.append((None, head + tree + offset, length) if pack == 0x7FFF else (pack, offset, length))
                yield crc, preload + length, parts


def map_inside(path: str):
    """checksum, size, where it lies in the map (None: packed smaller, so it can't be cut out)."""
    with open(path, "rb") as f:
        head = f.read(8 + 64 * 16)
        if head[:4] != b"VBSP":
            return
        start, length = struct.unpack_from("<II", head, 8 + 40 * 16)
        f.seek(start)
        lump = f.read(length)
    if not length:
        return
    with zipfile.ZipFile(io.BytesIO(lump)) as inside:
        for item in inside.infolist():
            at = None
            if item.compress_type == zipfile.ZIP_STORED:
                name, extra = struct.unpack_from("<HH", lump, item.header_offset + 26)
                at = start + item.header_offset + 30 + name + extra
            yield item.CRC, item.file_size, at


# Works out from which parts of the player's own copy each of Valve's files can
# be made.
def make(folder: str, path: str) -> int:
    originals = csgo_base.load()
    if not originals:
        raise RuntimeError("Make csgo_files.json first (csgo_base.py).")
    import csgo_earlier
    csgo_earlier.check_before_making("pieces", path)
    names, number, pieces = [], {}, {}

    def index_of(name):
        if name not in number:
            number[name] = len(names)
            names.append(name)
        return number[name]

    for name in sorted(originals):
        if not name.endswith(("_dir.vpk", ".bsp")):
            continue
        full = os.path.join(folder, name.replace("/", os.sep))
        if not os.path.isfile(full) or csgo_base.fingerprint(full) != originals[name]:
            raise RuntimeError("This CS:GO is not the one in csgo_files.json: " + name)
        if name.endswith(".bsp"):
            for crc, size, at in map_inside(full):
                parts = pieces.setdefault("%08x:%d" % (crc, size), [])
                if size and at is not None and (not parts or name == LEFT_OUT):
                    parts[:] = [[index_of(name), at, size]]
        else:
            for crc, size, parts in pack_inside(full):
                kept = pieces.setdefault("%08x:%d" % (crc, size), [])
                if size and not kept:
                    kept[:] = [[index_of(name if pack is None else "%s_%03d.vpk" % (name[:-8], pack)), at, much]
                               for pack, at, much in parts]
    for name in names:
        if name not in originals:
            raise RuntimeError("Valve's index names a pack that csgo_files.json does not have: " + name)
    pieces.pop("00000000:0", None)
    with gzip.open(path + ".new", "wt", encoding="utf-8") as f:
        json.dump({"files": names, "pieces": pieces}, f, separators=(",", ":"))
    before = load(path) if os.path.isfile(path) else {"pieces": {}}
    csgo_earlier.remember(pieces={key: before["files"][at[0][0]] if at else "a map" for key, at in before["pieces"].items()},
                          path=csgo_earlier.beside_list(path),
                          lists={"pieces": csgo_base.fingerprint(path + ".new"), "pieces_made_with": csgo_base.fingerprint(csgo_base.list_path())})
    os.replace(path + ".new", path)
    return len(pieces)


def prove(folder: str, manifest_files: list) -> list:
    """Makes every marked piece out of a real CS:GO. Gives back the names that do not come out right."""
    wrong = []
    for entry in manifest_files:
        if not entry.get("made_from"):
            continue
        digest = hashlib.sha256()
        for part in entry["made_from"]:
            with open(os.path.join(folder, part["file"].replace("/", os.sep)), "rb") as f:
                f.seek(part["at"])
                digest.update(f.read(part["size"]))
        if digest.hexdigest() != entry["sha256"]:
            wrong.append(entry["path"])
    return wrong


if __name__ == "__main__":
    if len(sys.argv) == 3:
        with open(sys.argv[2], encoding="utf-8") as f:
            listed = json.load(f)["files"]
        bad = prove(sys.argv[1], listed)
        sys.exit("WRONG: " + ", ".join(bad[:20]) if bad else "All %d pieces come out right." % sum(1 for e in listed if e.get("made_from")))
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print("%d pieces written to %s" % (make(sys.argv[1], os.path.join(os.path.dirname(os.path.abspath(__file__)), LIST_NAME)), LIST_NAME))
