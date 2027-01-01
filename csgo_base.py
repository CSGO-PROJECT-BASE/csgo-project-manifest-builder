"""Which files of a release are CS:GO's own (28 Dec 2026).

The installer can take Valve's files from the player's own Steam copy. The
update list says which ones those are: a file with the same place and the same
fingerprint as in the original CS:GO gets "from_csgo": true. A Valve file that
we changed has another fingerprint, so it is not marked and comes from us.

The original's fingerprints are in csgo_files.json, made once from an untouched
copy of CS:GO (Steam app 4465480):

    python csgo_base.py "<folder with the original CS:GO>"

Without that file the release stops (valve_stays_out.py). The same content in another
place, and pieces out of Valve's packs and maps: csgo_pieces.py.
Installers that do not know the mark ignore it.
Made again, the fingerprints from before are kept: csgo_earlier.py.
"""
import hashlib
import json
import os
import sys

LIST_NAME = "csgo_files.json"


def beside(name: str) -> str:
    """A file next to the builder, else the one packed into its program."""
    folder = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
    own = os.path.join(folder, name)
    return own if os.path.isfile(own) else os.path.join(getattr(sys, "_MEIPASS", folder), name)


def list_path() -> str:
    return beside(LIST_NAME)


def fingerprint(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            piece = f.read(4 * 1024 * 1024)
            if not piece:
                return digest.hexdigest()
            digest.update(piece)


def load(path: str = None) -> dict:
    """place in small letters -> fingerprint. Empty when there is no list."""
    path = path or list_path()
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as f:
        files = json.load(f)["files"]
    if not isinstance(files, dict) or not all(len(v) == 64 for v in files.values()):
        raise RuntimeError("%s is damaged. Make it again with csgo_base.py." % path)
    return files


def mark(manifest_files: list, log, path: str = None) -> int:
    """Marks the entries in place. Returns how many."""
    original = load(path)
    if not original:
        log("CS:GO's own files are not marked (%s is not there)." % LIST_NAME)
        return 0
    count = size = 0
    for entry in manifest_files:
        entry.pop("from_csgo", None)
        if original.get(entry["path"].replace("\\", "/").lower()) == entry["sha256"]:
            entry["from_csgo"] = True
            count += 1
            size += entry["size"]
    total = sum(entry["size"] for entry in manifest_files)
    log("CS:GO's own files, which the installer can take from Steam: %d (%.1f GB). Ours: %d (%.1f GB)."
        % (count, size / 1e9, len(manifest_files) - count, (total - size) / 1e9))
    if count < 1000:
        log("WARNING: that is far fewer than usual (about 3,000). Is this the right release folder?")
    return count


def make(folder: str, path: str) -> int:
    if not os.path.isfile(os.path.join(folder, "csgo", "steam.inf")):
        raise RuntimeError("That is not a CS:GO folder (csgo\\steam.inf is not there):\n" + folder)
    import csgo_earlier
    csgo_earlier.check_before_making("files", path)  # before half an hour of reading
    files = {}
    for where, _, names in os.walk(folder):
        for name in names:
            full = os.path.join(where, name)
            files[os.path.relpath(full, folder).replace("\\", "/").lower()] = fingerprint(full)
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump({"files": dict(sorted(files.items()))}, f, indent=0, ensure_ascii=False)
    # First, so what was known until now is never lost.
    csgo_earlier.remember(files=load(path), path=csgo_earlier.beside_list(path), lists={"files": fingerprint(path + ".new")})
    os.replace(path + ".new", path)
    return len(files)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print("%d files written to %s" % (make(sys.argv[1], os.path.join(os.path.dirname(os.path.abspath(__file__)), LIST_NAME)), LIST_NAME))
