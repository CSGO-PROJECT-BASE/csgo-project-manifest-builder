"""The builder's stop: what is exactly Valve's is never uploaded (28 Dec 2026).

manifest_core.py calls these. The lists beside the builder say what Valve's is:
csgo_files.json (whole files), csgo_pieces.json.gz (inside of packs and maps) and
csgo_left_out.json.gz (the Dust II copies, see csgo_pieces.py). csgo_earlier.json.gz
knows every CS:GO before this one. Without one of them the
release stops, as Valve's files would go out again without a word.
"""
import csgo_base
import csgo_earlier
import csgo_pieces
import gzip
import json
import os

LEFT_OUT_NAME = "csgo_left_out.json.gz"


def left_out(path: str = None) -> list:
    """The copies that stay on the update list for good, whether the release folder has them or not."""
    path = path or csgo_base.beside(LEFT_OUT_NAME)
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            files = json.load(f)["files"]
        if not files or not all(e["from_csgo"] and e["only_if_there"] and e["made_from"] and len(e["sha256"]) == 64 for e in files):
            raise ValueError("entries are not whole")
    except (OSError, EOFError, ValueError, KeyError, TypeError) as problem:
        raise RuntimeError("%s is missing or damaged (%s). Without it the next update would delete Dust II's loose files "
                           "from every player's PC, so the release stops." % (LEFT_OUT_NAME, problem))
    return files


def check_lists() -> None:
    """At the very start, before an hour of reading."""
    if not csgo_base.load():
        raise RuntimeError("%s is not there. Without it Valve's files would be uploaded, so the release stops. "
                           "See csgo_base.py." % csgo_base.LIST_NAME)
    csgo_pieces.load()
    csgo_earlier.check_belongs(csgo_base.list_path(), csgo_pieces.list_path())
    left_out()


def not_really_gone(removed: list) -> list:
    """Of the published files that are not in the release folder: without the ones that stay on the list."""
    kept = {e["path"].lower() for e in left_out()}
    return [p for p in removed if p.lower() not in kept]


def compare_with_published(manifest_files: list, previous: dict, log, approve) -> None:
    """The published list also knows what is Valve's. A second pair of eyes, should our own lists be old or lost."""
    if not any(e.get("from_csgo") for e in (previous or {}).values()):
        log("The published list has no marks for Valve's files yet, nothing to compare.")
        return
    was = {e["sha256"]: e["path"] for e in (previous or {}).values() if e.get("from_csgo") and e.get("size")}
    ours = [e for e in manifest_files if not e.get("from_csgo")]
    lost = ["%s (was %s)" % (e["path"], was[e["sha256"]]) for e in ours if e["sha256"] in was]
    if lost:
        raise RuntimeError("%d file(s) are marked as Valve's in the published release, and this builder takes the same files for ours. "
                           "Its lists are old or not whole, so the release stops. Copy all the lists from where they were made, and "
                           "build the builder's window again:\n  %s" % (len(lost), "\n  ".join(lost[:20])))
    changed = [e["path"] for e in ours if ((previous or {}).get(e["path"].lower()) or {}).get("from_csgo")]
    if changed:
        approve("valve_place_now_ours",
                "%d file(s) were Valve's own in the published release and count as ours now:\n\n  %s\n\n"
                "Yes only if WE changed them on purpose: they will be uploaded. If they come from a newer CS:GO, answer No. "
                "Then this builder's lists are too old.\n\nDid we change them?"
                % (len(changed), "\n  ".join(changed[:25]) + ("\n  ... and %d more" % (len(changed) - 25) if len(changed) > 25 else "")))


def mark(files: list, manifest_files: list, previous: dict, log, approve) -> None:
    """`files`: (real file, name) of each entry. Marks Valve's, and adds the left out copies at the END of the list.
    `approve`(key, question) comes back only after a yes."""
    csgo_base.mark(manifest_files, log)
    stuck = csgo_pieces.find(manifest_files, [full for full, _ in files], csgo_base.load(), csgo_pieces.load())
    if stuck:
        raise RuntimeError("%d file(s) are exactly what Valve has inside a map, and the installer can't cut them out there. "
                           "We don't give out Valve's files. Take them out of the release folder:\n  %s"
                           % (len(stuck), "\n  ".join(stuck[:20])))
    old = csgo_earlier.find(manifest_files, [full for full, _ in files], csgo_pieces.crc_of, csgo_earlier.load())
    if old:
        raise RuntimeError("%d file(s) are Valve's from an EARLIER CS:GO. We don't give out Valve's files, so the release stops. "
                           "Put the ones from the new CS:GO in the release folder, or take them out. See \"If Valve changes CS:GO\" "
                           "in READ ME - easier downloads:\n  %s" % (len(old), "\n  ".join("%s (was %s)" % one for one in old[:20])))
    compare_with_published(manifest_files, previous, log, approve)
    there = {e["path"].lower() for e in manifest_files}
    added = [e for e in left_out() if e["path"].lower() not in there]
    made = [e for e in manifest_files if e.get("made_from") and not e.get("only_if_there")]
    log("Valve's content in other places: %d small file(s) the installer makes out of CS:GO, %d Dust II copies nobody gets new."
        % (len(made), len(added) + sum(1 for e in manifest_files if e.get("only_if_there"))))
    # An installer from before this rule asks us for these and gets nothing.
    late = [e["path"] for e in manifest_files if e.get("from_csgo") and not e.get("only_if_there") and previous
            and (previous.get(e["path"].lower()) or {}).get("sha256") != e["sha256"]]
    if late:
        log("WARNING: %d of Valve's files are new or changed since the published release. Players with an installer older than "
            "28 Dec 2026 can't get them. They need the new installer first:" % len(late))
        for path in late[:20]:
            log("    " + path)
    manifest_files.extend(dict(e) for e in added)


def may_upload(entry: dict) -> bool:
    return not entry.get("from_csgo")
