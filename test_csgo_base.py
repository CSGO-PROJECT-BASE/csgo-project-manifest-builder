"""Checks for csgo_base.py: python test_csgo_base.py. Uses a small made-up folder."""
import os
import tempfile

import csgo_base

work = tempfile.mkdtemp(prefix="cs base ")
game = os.path.join(work, "game")
os.makedirs(os.path.join(game, "csgo", "Maps"))
for name, text in {"csgo/steam.inf": b"inf", "csgo/Maps/de_dust2.bsp": b"dust", "csgo/changed.txt": b"valve"}.items():
    with open(os.path.join(game, name), "wb") as f:
        f.write(text)
listed = os.path.join(work, "list.json")
import gzip
with gzip.open(os.path.join(work, "csgo_earlier.json.gz"), "wt") as f:
    f.write('{"files": {}, "pieces": {}, "lists": {}}')
assert csgo_base.make(game, listed) == 3
print("PASS  the list is made")


def entry(path, data):
    return {"path": path, "sha256": csgo_base.hashlib.sha256(data).hexdigest(), "size": len(data), "r2_key": "k"}


release = [entry("csgo/maps/DE_dust2.bsp", b"dust"), entry("csgo/changed.txt", b"ours"), entry("csgo/new.txt", b"dust")]
said = []
assert csgo_base.mark(release, said.append, listed) == 1
assert release[0].get("from_csgo") is True and "from_csgo" not in release[1] and "from_csgo" not in release[2]
print("PASS  only the same place with the same fingerprint is marked")
assert csgo_base.mark(release[1:], said.append, os.path.join(work, "none.json")) == 0
print("PASS  no list: nothing marked (valve_stays_out.py stops the release then)")
with open(listed, "w") as f:
    f.write('{"files": {"a": "short"}}')
try:
    csgo_base.load(listed)
    raise SystemExit("FAIL  a damaged list was taken")
except RuntimeError:
    print("PASS  a damaged list stops the release")
# The real list, from the download through Steam on 28 December 2026.
real = csgo_base.load()
assert len(real) == 3074 and "csgo/pak01_dir.vpk" in real
for ours in ("csgo/cfg/server_blacklist.txt", "csgo/maps/graphs/de_dust2.ain", "csgo/maps/graphs/de_inferno.ain", "csgo/maps/graphs/de_mirage.ain"):
    assert ours not in real
print("PASS  the real list: 3,074 files, without the 4 that Valve does not give out")
print("ALL GOOD")
