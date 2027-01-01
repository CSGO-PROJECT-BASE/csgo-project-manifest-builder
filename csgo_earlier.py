"""Every earlier CS:GO, so an old Valve file never counts as ours (28 Dec 2026).

When Valve changes CS:GO, csgo_files.json and csgo_pieces.json.gz are made again.
The old Valve files still lie in our release folder then, and no longer match the
lists: they would look like files that we changed, and be uploaded. So csgo_base.py and
csgo_pieces.py first write what they knew into csgo_earlier.json.gz, by themselves.
It only ever grows. A release with an old Valve file in it stops (valve_stays_out.py).

    "files":  {fingerprint: name}       whole files
    "pieces": {"checksum:size": name}   what lay inside packs and maps
    "lists":  {"files", "pieces", "pieces_made_with"}   fingerprints of the two lists
              this memory belongs to. An empty memory that belongs to them says: there has
              only ever been one CS:GO. One that belongs to others was not copied along.
"""
import gzip
import json
import os

import csgo_base

LIST_NAME = "csgo_earlier.json.gz"


def load(path: str = None) -> dict:
    path = path or csgo_base.beside(LIST_NAME)
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        if not all(isinstance(data[part], dict) for part in ("files", "pieces", "lists")):
            raise ValueError("it is not whole")
    except (OSError, EOFError, ValueError, KeyError, TypeError) as problem:
        raise RuntimeError("%s is missing or damaged (%s). Without it old Valve files could be uploaded, so this stops. "
                           "Put it back from a backup, never start an empty one." % (LIST_NAME, problem))
    return data


def beside_list(list_path: str) -> str:
    """The memory that belongs to a list: in the same folder."""
    return os.path.join(os.path.dirname(os.path.abspath(list_path)), LIST_NAME)


def check_belongs(files_list: str, pieces_list: str) -> None:
    """Before a release: the memory and the two lists are one set."""
    known = load()["lists"]
    now = csgo_base.fingerprint(files_list)
    if known.get("files") != now or known.get("pieces") != csgo_base.fingerprint(pieces_list):
        raise RuntimeError("%s does not belong to the lists beside it, so it may not know the CS:GO versions before this one. "
                           "Copy csgo_files.json, csgo_pieces.json.gz and %s together from where the lists were made."
                           % (LIST_NAME, LIST_NAME))
    if known.get("pieces_made_with") != now:
        raise RuntimeError("csgo_files.json was made again, csgo_pieces.json.gz was not. Run csgo_pieces.py with the same CS:GO first.")


def check_before_making(kind: str, list_path: str) -> None:
    """`kind`: "files" or "pieces". The list that is about to be replaced must be the one this memory knows."""
    known = load(beside_list(list_path))["lists"].get(kind)
    name = os.path.basename(list_path)
    if known is None and not os.path.isfile(list_path):
        return  # the very first one
    if not os.path.isfile(list_path):
        raise RuntimeError("The old %s is gone, so what it knew can't be remembered and Valve's old files could be uploaded later. "
                           "Nothing was made. Put the old one back from a backup, then run this again." % name)
    if known != csgo_base.fingerprint(list_path):
        raise RuntimeError("%s does not belong to the old %s. Nothing was made. Put both back from the same backup, "
                           "then run this again." % (LIST_NAME, name))


def remember(files: dict = None, pieces: dict = None, path: str = None, lists: dict = None) -> None:
    path = path or csgo_base.beside(LIST_NAME)
    data = load(path)
    data["lists"].update(lists or {})
    for name, digest in (files or {}).items():
        data["files"].setdefault(digest, name)
    data["pieces"].update({key: name for key, name in (pieces or {}).items() if key not in data["pieces"]})
    with gzip.open(path + ".new", "wt", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(path + ".new", path)


def find(manifest_files: list, places: list, crc_of, data: dict) -> list:
    """What nobody marked, but an earlier CS:GO had: (name in the release, name in that CS:GO)."""
    sizes = {int(key.split(":")[1]) for key in data["pieces"]}
    old = []
    for entry, real in zip(manifest_files, places):
        if entry.get("from_csgo") or entry["size"] == 0:
            continue
        name = data["files"].get(entry["sha256"])
        if name is None and entry["size"] in sizes:
            name = data["pieces"].get("%08x:%d" % (crc_of(real), entry["size"]))
        if name is not None:
            old.append((entry["path"], name))
    return old
