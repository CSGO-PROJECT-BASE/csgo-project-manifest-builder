#!/usr/bin/env python3
"""
CS:GO Project - Release Manifest Builder (command line)
===========================================================
Run this on the machine (or CI runner) that has the finished game build.
It does NOT run on the player's machine - it's the tool you use every time
you cut a new build/patch.

7 Oct 2026: this file is now only the command line. The work is done by
manifest_core.py, which must sit beside it and is the very same code the
window (build_manifest_gui.py) uses. Before this the command line had its own
copy, which had fallen behind: it wrote no schema_version, never updated
release_config.json, never cleaned old files out of the bucket and used an
older retry setting. It now does everything the window does, in the same
order, with the same checks.

What a run does (see the top of manifest_core.py for the order and why):
  1. Reads what is published now. If that cannot be read, it stops.
  2. Walks the build folder, leaving out the exclusion list and the built-in
     junk rules, and shows what is new and what would be removed.
  3. Works out the sha256 of every file (unchanged files come from the hash
     cache; --recheck-all reads everything again).
  4. Marks what is exactly Valve's. That is never uploaded, players take it
     from CS:GO in Steam (valve_stays_out.py).
  5. Uploads a gzip copy of each new or changed file to
         files/<hash[0:2]>/<hash[2:4]>/<hash>.gz
  6. Uploads manifest.json, then release_config.json.
  7. Cleans old files out of the bucket.

QUESTIONS NEED A FLAG
---------------------
Where the window would ask "are you sure?", the command line stops (or, for
the clean-up, skips it) unless the matching flag was given:
    --allow-version-not-higher   the version is not above the published one
    --allow-new-files            new files in the top folder, csgo, csgo/cfg,
                                 csgo_gc, or a top folder never published
    --allow-removals             many published files are missing from this
                                 build (the installer deletes them from PCs)
    --allow-large-cleanup        the clean-up would delete more than about a
                                 fifth of what is stored
    --yes                        all of the above

EXCLUSIONS - THE GUI OWNS THEM
------------------------------
Which files are held out of a release is decided in ONE place: the "Choose
excluded files..." picker in the Manifest Builder GUI. Every time you save a
selection there, the GUI writes it to the shared settings file AND to a
portable exclusions.json beside the tool. This script reads that same list.
On top of it, manifest_core.py always leaves out a short built-in list of
run-time and junk files (ALWAYS_EXCLUDED_PATHS, ALWAYS_EXCLUDED_NAME_PATTERNS),
even with --no-exclusions.

Resolution order (first hit wins):
    1. --exclusions <file>     an explicit JSON file
    2. the shared GUI settings file (what the picker just saved)
    3. exclusions.json beside this script, or in the build dir
       (for a CI box that has no GUI settings file - copy it there)
    4. nothing excluded

--no-exclusions forces an empty list, and --print-exclusions shows what
would be used and exits. The resolved list is always printed before any
hashing starts, and is recorded in manifest.json as "excluded_paths".

If the list comes back empty this script REFUSES to run unless you pass
--allow-no-exclusions. An empty list means every file in the build folder
ships - including, if the launcher has ever been run in that folder, its
WebView2 EBWebView profile and this machine's own csgo_gc inventory. That
has broken live installs before; it should be a deliberate choice, not the
result of running this on a box where the GUI has never saved anything.

Usage:
    python build_manifest_cli.py --build-dir "D:\\CS_Build" --version 0.0.1 \\
        --bucket cs-patch-files --endpoint https://<account_id>.r2.cloudflarestorage.com

Requires:
    pip install boto3

Cloudflare R2 credentials (NOT public bucket credentials - these need
write access) are read from environment variables, the same way the AWS
CLI/boto3 normally expects them:
    R2_ACCESS_KEY_ID
    R2_SECRET_ACCESS_KEY

Create these under Cloudflare dashboard -> R2 -> Manage R2 API Tokens.
Scope the token to "Object Read & Write" on the buckets this tool uses only -
this script (and the CI box running it) should never hold a token that can
touch anything else in your Cloudflare account.
"""

import argparse
import json
import os
import sys

import manifest_core as core
from manifest_core import (
    EXCLUSIONS_FILENAME, collect_files, merge_exclusions, norm_rel,
)

if core.boto3 is None:
    sys.exit(
        "boto3 is required. Install it with:\n"
        "    pip install boto3 --break-system-packages\n"
        "(drop --break-system-packages if you're in a venv)"
    )


# ---------------------------------------------------------------------------
# Exclusions (read from what the GUI saved - never defined here)
# ---------------------------------------------------------------------------
def settings_path() -> str:
    """The GUI's settings file. Not created here if it does not exist."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
            os.path.expanduser("~"), ".config"
        )
    return os.path.join(base, "CsgoProjectManifestBuilder", "settings.json")


def _clean_list(values) -> list:
    if not isinstance(values, list):
        return []
    return sorted({norm_rel(v) for v in values if isinstance(v, str) and norm_rel(v)},
                  key=str.lower)


def _read_exclusions_file(path: str):
    """Accept either a bare JSON list or an object with an excluded_paths key,
    so the GUI's settings.json and its portable exclusions.json both work."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if isinstance(data, list):
        return _clean_list(data)
    if isinstance(data, dict) and "excluded_paths" in data:
        return _clean_list(data.get("excluded_paths"))
    return None


def resolve_exclusions(build_dir: str, explicit_file: str = None,
                       disabled: bool = False):
    """Find the exclusion list the GUI last saved. Returns (paths, source)."""
    if disabled:
        return [], "--no-exclusions"

    if explicit_file:
        paths = _read_exclusions_file(explicit_file)
        if paths is None:
            sys.exit("Could not read an exclusion list from: %s" % explicit_file)
        return paths, explicit_file

    candidates = [
        settings_path(),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), EXCLUSIONS_FILENAME),
        os.path.join(build_dir, EXCLUSIONS_FILENAME),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            paths = _read_exclusions_file(candidate)
            if paths is not None:
                return paths, candidate
    return [], "no exclusion list found"


def print_exclusions(build_dir, excluded_paths, source):
    """The exclusion list is the one thing about a release that is easy to get
    wrong and impossible to see afterwards, so it goes to stdout verbatim
    before anything is hashed."""
    print("Exclusion list source: %s" % source)
    if not excluded_paths:
        print("From the picker: NOTHING.")
    else:
        print("Excluding %d path(s), as selected in the GUI picker:" % len(excluded_paths))
        for path in excluded_paths:
            present = os.path.exists(os.path.join(build_dir, path.replace("/", os.sep)))
            print("    - %s%s" % (path, "" if present else "   [not present in this build]"))
    print("Always left out (built in): %s" % ", ".join(
        core.ALWAYS_EXCLUDED_PATHS + core.ALWAYS_EXCLUDED_NAME_PATTERNS))


QUESTION_FLAGS = {
    "version_not_higher": "allow_version_not_higher",
    "new_unusual_files": "allow_new_files",
    "many_removed": "allow_removals",
    "large_cleanup": "allow_large_cleanup",
    "valve_place_now_ours": "allow_valve_place_now_ours",
}
NOT_BY_YES = ("valve_place_now_ours",)  # only its own flag, after reading the names


# The command line: reads the options and starts the build.
def main():
    parser = argparse.ArgumentParser(
        description="Build and upload a CS:GO Project release manifest. "
                    "Exclusions come from the GUI picker, not from this file."
    )
    parser.add_argument("--build-dir", required=True, help="Path to the finished build output.")
    parser.add_argument("--version", help="Version string for this release, e.g. 0.0.1")
    parser.add_argument("--bucket", help="R2 patch bucket name to upload into.")
    parser.add_argument("--endpoint",
                         help="R2 S3 API endpoint, e.g. https://<account_id>.r2.cloudflarestorage.com")
    parser.add_argument("--patch-base-url", default=core.CUSTOM_PATCH_BASE_URL,
                         help="Public https address of the patch bucket (default %(default)s).")
    parser.add_argument("--workers", type=int, default=8, help="Parallel workers (default 8).")
    parser.add_argument("--gzip-level", type=int, default=core.DEFAULT_GZIP_LEVEL,
                         help="gzip compression level 1-9 (default %(default)s).")
    parser.add_argument("--dry-run", action="store_true",
                         help="Hash and build the manifest locally without uploading anything.")
    parser.add_argument("--recheck-all", action="store_true",
                         help="Read every file again instead of trusting the hash cache.")
    parser.add_argument("--installer-version", help="Newest installer version, e.g. 0.0.1")
    parser.add_argument("--installer-url", help="https address of CsgoProjectInstaller.exe")
    parser.add_argument("--installer-sha256", help="SHA-256 of that exact installer file")
    parser.add_argument("--installer-second-url",
                         help="A second address for the same installer, used when the first cannot be reached.")
    parser.add_argument("--exclusions", metavar="FILE",
                         help="Read the exclusion list from this JSON file instead of "
                              "the GUI settings (a bare list, or an object with "
                              "excluded_paths).")
    parser.add_argument("--no-exclusions", action="store_true",
                         help="Use no picker list (the built-in junk rules still "
                              "apply). Implies --allow-no-exclusions.")
    parser.add_argument("--allow-no-exclusions", action="store_true",
                         help="Proceed even though the resolved exclusion list is empty.")
    parser.add_argument("--print-exclusions", action="store_true",
                         help="Show the exclusion list that would be used, then exit.")
    parser.add_argument("--allow-version-not-higher", action="store_true")
    parser.add_argument("--allow-new-files", action="store_true")
    parser.add_argument("--allow-removals", action="store_true")
    parser.add_argument("--allow-large-cleanup", action="store_true")
    parser.add_argument("--allow-valve-place-now-ours", action="store_true",
                         help="WE changed the Valve files the builder names: they may be uploaded as ours.")
    parser.add_argument("--yes", action="store_true",
                         help="Answer yes to every question (all the --allow-... flags but the one about Valve's files).")
    args = parser.parse_args()

    if not os.path.isdir(args.build_dir):
        sys.exit("Build dir not found: %s" % args.build_dir)

    excluded_paths, source = resolve_exclusions(
        args.build_dir, args.exclusions, args.no_exclusions
    )

    if args.print_exclusions:
        print_exclusions(args.build_dir, excluded_paths, source)
        skipped = []
        kept = len(collect_files(args.build_dir, excluded_paths, skipped))
        for rel, pattern in skipped:
            print("    left out by a built-in name rule: %s   [%s]" % (rel, pattern))
        print("\n%d file(s) would ship." % kept)
        return

    if not excluded_paths and not (args.allow_no_exclusions or args.no_exclusions):
        sys.exit(
            "Refusing to build: the exclusion list is empty (%s).\n\n"
            "Every file in the build folder would be manifested and pushed to "
            "existing installs - including, if the launcher has ever run in "
            "that folder, its WebView2 EBWebView profile and this machine's "
            "own csgo_gc inventory.\n\n"
            "Open the Manifest Builder GUI, use 'Choose excluded files...' to "
            "make a selection (there is an 'Add recommended' button), and it "
            "will be picked up here automatically. On a machine with no GUI "
            "settings, copy the tool's %s next to this script or into the "
            "build folder, or pass --exclusions <file>.\n\n"
            "If you really do mean to ship everything, pass "
            "--allow-no-exclusions." % (source, EXCLUSIONS_FILENAME)
        )

    missing = [name for name, value in (
        ("--version", args.version), ("--bucket", args.bucket),
        ("--endpoint", args.endpoint)) if not value]
    if missing:
        sys.exit("Missing required argument(s): %s" % ", ".join(missing))

    access_key = os.environ.get("R2_ACCESS_KEY_ID")
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY")
    if not access_key or not secret_key:
        sys.exit(
            "Set R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY environment "
            "variables (a scoped R2 API token with write access), then re-run."
        )

    print("Scanning %s ..." % args.build_dir)
    print_exclusions(args.build_dir, excluded_paths, source)

    def confirm(key, message):
        flag = QUESTION_FLAGS.get(key)
        allowed = (args.yes and key not in NOT_BY_YES) or bool(flag and getattr(args, flag, False))
        if not allowed:
            print("\n%s\n\nNot allowed on the command line without --%s (or --yes).\n"
                  .replace(" (or --yes)", "" if key in NOT_BY_YES else " (or --yes)")
                  % (message, (flag or key).replace("_", "-")))
        return allowed

    last = {"label": None, "shown": 0}

    def progress(done, total, label):
        if label != last["label"]:
            last["label"], last["shown"] = label, 0
        if done - last["shown"] >= 250 or done == total:
            last["shown"] = done
            print("  %s: %d/%d" % (label, done, total))

    try:
        core.build_release(
            build_dir=args.build_dir,
            version=args.version,
            patch_bucket=args.bucket,
            endpoint=args.endpoint,
            patch_base_url=args.patch_base_url,
            access_key=access_key,
            secret_key=secret_key,
            workers=args.workers,
            gzip_level=args.gzip_level,
            dry_run=args.dry_run,
            excluded_paths=excluded_paths,
            log_cb=print,
            progress_cb=progress,
            confirm_cb=confirm,
            recheck_all=args.recheck_all,
            config_overrides={
                "installer_version": args.installer_version,
                "installer_url": args.installer_url,
                "installer_sha256": args.installer_sha256,
                "installer_urls": [args.installer_second_url] if args.installer_second_url else None,
            },
            # As before, the command line writes its local copies of
            # manifest.json and release_config.json to the current folder.
            output_dir=os.getcwd(),
        )
    except core.ReleaseStopped as exc:
        sys.exit("\nRELEASE STOPPED: %s" % exc)

    if args.dry_run:
        print("\n(This was a dry run - nothing was actually uploaded.)")


if __name__ == "__main__":
    main()
