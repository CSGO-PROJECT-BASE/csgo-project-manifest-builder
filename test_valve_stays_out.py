"""Checks for the builder's stop: python test_valve_stays_out.py. A made-up release and a
made-up storage: nothing goes to the internet."""
import datetime
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import zipfile
import zlib

import csgo_base
import csgo_earlier
import csgo_pieces
import manifest_core as core
import valve_stays_out

bad = 0


def check(ok, what):
    global bad
    bad += not ok
    print(("PASS  " if ok else "FAIL  ") + what)


work = tempfile.mkdtemp(prefix="cs valve ")
game, release, out = (os.path.join(work, n) for n in ("game", "release", "out"))
os.makedirs(out)


def put(folder, name, data):
    path = os.path.join(folder, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def a_map(inside, how=zipfile.ZIP_STORED):
    lump = io.BytesIO()
    with zipfile.ZipFile(lump, "w", how) as z:
        for name, data in inside.items():
            z.writestr(name, data)
    lump = lump.getvalue()
    head = bytearray(8 + 64 * 16)
    head[:4] = b"VBSP"
    struct.pack_into("<II", head, 8 + 40 * 16, len(head) + 100, len(lump))
    return bytes(head) + b"m" * 100 + lump


sticker, wall, light = b"sticker model" * 90, b"dust wall" * 70, b"light" * 33
tree = (b"vtx\0models\0sticker\0" + struct.pack("<IHHIIH", zlib.crc32(sticker), 10, 0, 7, len(sticker) - 10, 0xFFFF) + sticker[:10]
        + b"\0\0\0")
put(game, "csgo/pak01_dir.vpk", struct.pack("<III", 0x55AA1234, 1, len(tree)) + tree)
put(game, "csgo/pak01_000.vpk", b"seven b" + sticker[10:] + b"rest")
put(game, "csgo/maps/de_dust2.bsp", a_map({"models/wall.vtx": wall, "sp_0.vhv": light}))
put(game, "csgo/maps/de_packed.bsp", a_map({"x.txt": b"squeezed in here " * 50}, zipfile.ZIP_DEFLATED))
put(game, "csgo/maps/de_dust2.jpg", b"picture")
put(game, "csgo/steam.inf", b"inf")
put(game, "csgo/client.dll", b"valve's client")
put(game, "csgo/empty.txt", b"")
base, pieces, gone = (os.path.join(work, n) for n in ("files.json", "pieces.gz", "left.gz"))
earlier = os.path.join(work, csgo_earlier.LIST_NAME)
import gzip
with gzip.open(earlier, "wt") as f:
    f.write('{"files": {}, "pieces": {}, "lists": {}}')
csgo_base.make(game, base)
real_beside = csgo_base.beside
csgo_base.beside = lambda name: {csgo_base.LIST_NAME: base, csgo_pieces.LIST_NAME: pieces, valve_stays_out.LEFT_OUT_NAME: gone, csgo_earlier.LIST_NAME: earlier}[name]
csgo_pieces.make(game, pieces)

shutil.copytree(game, release)
os.remove(os.path.join(release, "csgo", "maps", "de_packed.bsp"))
put(release, "csgo/client.dll", b"our client")
put(release, "assets/maps/dust2.jpg", b"picture")
put(release, "csgo/models/stickers/ours.vtx", sticker)
put(release, "csgo/models/wall.vtx", wall)
put(release, "csgo/maps/mapvpk/de_dust2/sp_0.vhv", light)
put(release, "csgo/ours.txt", b"")
put(release, "Launcher.exe", b"launcher")
listed = [{"path": n, "sha256": csgo_base.fingerprint(os.path.join(release, n)), "size": os.path.getsize(os.path.join(release, n))}
          for n in ("csgo/models/wall.vtx", "csgo/maps/mapvpk/de_dust2/sp_0.vhv")]
for e in listed:
    e["r2_key"] = core.r2_key_for(e["sha256"])
first = [dict(e) for e in listed]
csgo_base.mark(first, lambda t: None)
csgo_pieces.find(first, [os.path.join(release, e["path"]) for e in first], csgo_base.load(), csgo_pieces.load())
import gzip
with gzip.open(gone, "wt") as f:
    json.dump({"files": first}, f)
check(all(e.get("only_if_there") for e in first), "loose Dust II copies are told by where they come from")


class Storage:
    """Stands in for the storage on the internet."""
    def __init__(self):
        self.held = {}

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.held[Key])}

    def put_object(self, Bucket, Key, Body, **_):
        self.held[Key] = Body if isinstance(Body, bytes) else Body.read()


store = Storage()
core.boto3 = core.boto3 or object()
core.make_s3_client = lambda *a: store
core.list_existing_keys = lambda s3, bucket: {k: len(v) for k, v in store.held.items() if k.startswith("files/")}
core.hash_cache_path = lambda: os.path.join(work, "cache.json")
core.upload_compressed_file = lambda s3, bucket, full, key, level, temp, digest: store.held.__setitem__(key, open(full, "rb").read())
core.prune_orphaned_objects = lambda *a, **k: None
said = []


def publish(version, **more):
    del said[:]
    return core.build_release(build_dir=release, version=version, patch_bucket="b", endpoint="https://x", access_key="a",
                              patch_base_url="https://updates.example", secret_key="s", workers=2, gzip_level=1, dry_run=False,
                              log_cb=said.append, output_dir=out, config_overrides=more.get("set"), confirm_cb=lambda key, text: said.append("ASKED " + key) or more.get("no") != key)


store.held["release_config.json"] = json.dumps({"version": "1.0.0", "full_archive_url": "https://old/x.7z", "full_archive_key": "x.7z",
                                                "full_archive_size": 5}).encode()
store.held["manifest.json"] = json.dumps({"version": "1.0.0", "files": []}).encode()
manifest, config = publish("1.0.1")
NO_MARKS = "The published list has no marks for Valve's files yet, nothing to compare."
check(NO_MARKS in said, "the first release with marks says that there is nothing to compare")
entries = {e["path"]: e for e in manifest["files"]}
held = [v for k, v in store.held.items() if k.startswith("files/")]
check(manifest["valve_marked"] is True, "the list says that it is marked")
check(sorted(v for v in held) == sorted([b"our client", b"launcher", b""]), "only ours is uploaded: the changed client, the launcher, an empty file")
check(entries["csgo/client.dll"].get("from_csgo") is None, "a Valve file that we changed is ours")
check(entries["csgo/pak01_000.vpk"]["from_csgo"] and "made_from" not in entries["csgo/pak01_000.vpk"], "a file in its own place comes whole from Steam")
check(entries["assets/maps/dust2.jpg"]["made_from"] == [{"file": "csgo/maps/de_dust2.jpg", "at": 0, "size": 7}], "the picture: a copy of a whole file")
parts = entries["csgo/models/stickers/ours.vtx"]["made_from"]
check([p["file"] for p in parts] == ["csgo/pak01_dir.vpk", "csgo/pak01_000.vpk"], "a piece that lies in two files of a pack")
check(csgo_pieces.prove(game, manifest["files"]) == [], "every piece comes out right")
wrong = [dict(entries["csgo/models/stickers/ours.vtx"], sha256="0" * 64)]
check(len(csgo_pieces.prove(game, wrong)) == 1, "and a wrong one is noticed")
check(config["full_archive_key"] == "x.7z" and config["full_archive_size"] == 5, "the old download's settings are carried on")
# The Dust II copies leave the release folder: they stay on the list.
shutil.rmtree(os.path.join(release, "csgo", "models", "stickers"))
os.remove(os.path.join(release, "csgo", "models", "wall.vtx"))
shutil.rmtree(os.path.join(release, "csgo", "maps", "mapvpk"))
manifest, _ = publish("1.0.2")
check(NO_MARKS not in said, "and the next one compares")
entries = {e["path"]: e for e in manifest["files"]}
check("csgo/models/wall.vtx" in entries and entries["csgo/maps/mapvpk/de_dust2/sp_0.vhv"]["only_if_there"], "left out of the folder, still on the list")
check("csgo/models/stickers/ours.vtx" not in entries, "one of ours that goes really goes")
check(not any("wall.vtx" in line for line in said), "and nobody is told that they go")


def stops(what, change, why="", **more):
    before = dict(store.held)
    change()
    try:
        publish("1.0.3", **more)
        check(False, what)
    except core.ReleaseStopped as stop:
        check(store.held == before and why in stop.reason, what + ": stopped, nothing uploaded (" + str(stop).split("\n")[0][:70] + ")")


keep = os.path.join(work, "kept")
for name, listing in (("Valve's files", base), ("the insides", pieces), ("the Dust II copies", gone), ("every earlier CS:GO", earlier)):
    stops("without the list of " + name, lambda: shutil.move(listing, keep))
    with open(listing, "wb") as f:
        f.write(b"broken")
    stops("with a broken list of " + name, lambda: None)
    shutil.move(keep, listing)
stops("something packed smaller inside a map", lambda: put(release, "csgo/x.txt", b"squeezed in here " * 50))
os.remove(os.path.join(release, "csgo", "x.txt"))
put(release, "csgo/new valve name.jpg", b"picture")
publish("1.0.3")
check(any("installer older than" in line for line in said), "a warning when a Valve file is new since the last release")
# A place of Valve's that holds ours now: asked, once.
ASKED = "ASKED valve_place_now_ours"
stops("a Valve file is another one now, and nobody says that we changed it", lambda: put(release, "csgo/maps/de_dust2.jpg", b"new picture"),
      "not approved as ours", no="valve_place_now_ours")
check(any("csgo/maps/de_dust2.jpg" in line for line in said if line.startswith("QUESTION")), "the question names it")
manifest, _ = publish("1.0.3")
check(ASKED in said and store.held.get(core.r2_key_for(csgo_base.hashlib.sha256(b"new picture").hexdigest())) == b"new picture",
      "after a yes our changed one goes out")
publish("1.0.3")
check(ASKED not in said, "and it isn't asked again")
put(release, "csgo/maps/de_dust2.jpg", b"picture")
publish("1.0.3")
check(ASKED not in said, "nor when Valve's own comes back")


def set_of_lists():
    return {path: open(path, "rb").read() for path in (base, pieces, earlier)}


def put_back(lists):
    for path, data in lists.items():
        with open(path, "wb") as f:
            f.write(data)


def refuses(what, make, why):
    before = {path: open(path, "rb").read() for path in (base, pieces, earlier) if os.path.isfile(path)}
    try:
        make()
        check(False, what)
    except RuntimeError as stop:
        check(why in str(stop) and before == {path: open(path, "rb").read() for path in (base, pieces, earlier) if os.path.isfile(path)},
              what + ": stopped, nothing made")


first_set = set_of_lists()
check(csgo_earlier.load()["files"] == {} and csgo_earlier.load()["lists"], "an empty memory that belongs to its lists: only one CS:GO so far")
for name, listing, make in (("files", base, lambda: csgo_base.make(game, base)), ("pieces", pieces, lambda: csgo_pieces.make(game, pieces))):
    os.remove(listing)
    refuses("made again, but the old list of %s is gone" % name, make, "is gone")
    put_back(first_set)
# Valve changes CS:GO: a pack, and a loose file. The lists are made again, twice; the release folder is still the old one.
for text in (b"new and longer", b"newer still"):
    put(game, "csgo/pak01_000.vpk", b"seven b" + text)
    put(game, "csgo/steam.inf", text)
    put(game, "csgo/maps/de_dust2.bsp", a_map({"models/wall.vtx": text * 9, "sp_0.vhv": light}))
    pak = b"vtx\0models\0sticker\0" + struct.pack("<IHHIIH", zlib.crc32(text), 0, 0, 7, len(text), 0xFFFF) + b"\0\0\0"
    put(game, "csgo/pak01_dir.vpk", struct.pack("<III", 0x55AA1234, 1, len(pak)) + pak)
    csgo_base.make(game, base)
    stops("only half of the lists made again", lambda: None, "csgo_pieces.json.gz was not")
    csgo_pieces.make(game, pieces)
stops("old Valve files after Valve changed CS:GO", lambda: None, "from an EARLIER CS:GO")
new_set = set_of_lists()
stops("new lists, but the memory wasn't copied along", lambda: put_back({earlier: first_set[earlier]}), "does not belong to the lists")
refuses("made again with a memory that isn't theirs", lambda: csgo_base.make(game, base), "does not belong to the old")
put_back(new_set)
for name in ("csgo/pak01_000.vpk", "csgo/pak01_dir.vpk", "csgo/steam.inf", "csgo/maps/de_dust2.bsp"):
    shutil.copy(os.path.join(game, name), os.path.join(release, name))
manifest, _ = publish("1.0.4")
check(all(e.get("from_csgo") for e in manifest["files"] if e["path"].startswith("csgo/pak")), "with the new ones in the folder it goes out")
# A builder that was left behind, such as a window that wasn't built again: all three old, and they fit each other.
stops("old lists, though Valve's files are marked in the published list", lambda: put_back(first_set), "marked as Valve's in the published release")
put_back(new_set)
store.held["manifest.json"] = json.dumps({"version": "1.0.0", "files": [
    {"path": "csgo/pak01_000.vpk", "sha256": "1" * 64, "size": 9, "r2_key": "x", "from_csgo": True}]}).encode()
stops("old lists and new Valve files, before anything new was published", lambda: put_back(first_set), "not approved as ours", no="valve_place_now_ours")
put_back(new_set)
publish("1.0.4")
stops("a piece out of an old pack", lambda: put(release, "csgo/models/old.vtx", sticker), "from an EARLIER CS:GO")
os.remove(os.path.join(release, "csgo", "models", "old.vtx"))
csgo_base.beside = real_beside
valve_stays_out.check_lists()
print("PASS  the four real lists are whole")
shutil.rmtree(work, ignore_errors=True)
print("ALL GOOD" if not bad else "%d WENT WRONG" % bad)
sys.exit(1 if bad else 0)
