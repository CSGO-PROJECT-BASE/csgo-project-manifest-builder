#!/usr/bin/env python3
"""
CS:GO Project - Manifest Builder: the shared engine
======================================================
7 Oct 2026: everything that actually builds and publishes a release lives in
this one file. The window (build_manifest_gui.py) and the command line
(build_manifest_cli.py) both import it. Before this they each carried their
own copy of about 200 lines, and the copies had drifted apart (the command
line one wrote no schema_version, never updated release_config.json and never
cleaned the bucket). There is now one copy, so they cannot drift again.

This file has no window code in it and never asks a question itself. When it
needs a yes or no it calls confirm_cb(key, message); the window shows a box,
the command line looks for a flag.

ORDER OF A RELEASE (changed 7 Oct 2026 so a failure part-way leaves players
on a release that still works):
  1. Read what is published now (release_config.json and manifest.json).
     If that cannot be read, stop: nothing has been touched.
  2. Checks that need no upload: version number, what is new, what would be
     removed, the first-ever-release check.
  3. Work out the sha256 of every file (using the hash cache).
  4. (28 Dec 2026: no full .7z any more. CS:GO comes from the player's Steam,
     see valve_stays_out.py. What is published about the old one is carried on
     until it is switched off.)
  5. Upload new or changed files (each content only once).
  6. manifest.json goes live.   <- from here players see the new version
  7. release_config.json goes live.
  8. Clean-up of old files, last, and never able to fail the release.
"""

import fnmatch
import gzip
import hashlib
import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

import valve_stays_out

try:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError
except ImportError:
    boto3 = None
    Config = None
    ClientError = Exception


CHUNK_SIZE = 1024 * 1024

# Portable copy of the exclusion list, rewritten beside the tool every time
# the picker is saved. Same name in both tools.
EXCLUSIONS_FILENAME = "exclusions.json"

DEFAULT_GZIP_LEVEL = 6
# 7 Oct 2026: files of these types are already squeezed, so a high gzip level
# only burns time for no saving. They are still gzip-wrapped (the installer
# expects a .gz for every file) but at the fastest level.
ALREADY_COMPRESSED_GZIP_LEVEL = 1
ALREADY_COMPRESSED_EXTENSIONS = {
    ".webm", ".mp4", ".mkv", ".bik", ".mp3", ".ogg", ".jpg", ".jpeg", ".png",
    ".webp", ".gif", ".cab", ".zip", ".7z", ".gz", ".rar", ".woff", ".woff2",
}

# ---------------------------------------------------------------------------
# What is always left out
# ---------------------------------------------------------------------------
# 7 Oct 2026. The picker records exact paths that someone ticked, and it can
# only show files that exist at that moment. Files the game and the launcher
# write while they run are often not there to tick, or turn up later, and
# they were being published: the list of 7 Oct listed a demo header .tmp,
# ten round backups, a server log, six screenshots, a player mute list and
# five ".bak_" copies. Whatever is listed here is left out of EVERY release,
# on top of the ticked list.
#
# Exact places (a folder means everything in it):
ALWAYS_EXCLUDED_PATHS = [
    # Written by the launcher while it is open: a local port and a secret for
    # this one PC, and its queue of pending requests.
    "csgo_gc/mint_bridge.txt",
    "csgo_gc/mint_outbox.txt",
    # Log folders. Only these two places - a folder called logs deeper in the
    # game files is left alone.
    "logs",
    "csgo/logs",
    # 31 Oct 2026. Every player's own file, the same list the installer
    # protects. Before, these were only left out when someone had
    # ticked them in the picker, and three were going out to every player:
    # the installer's own .cs_filecheck.txt, price_cache.tsv and
    # csgo_project_queue.cfg. Anything that ships is written over each
    # player's own copy, and anything that stops shipping is removed from
    # their PC by an older installer, so these must never be in a release.
    # The launcher's settings, saved sign-in and saved state:
    "csgo_project_controller.cfg",
    "csgo_project_remember.cfg",
    "csgo_project_state.tsv",
    "csgo_project_identity.cfg",
    "csgo_project_queue.cfg",
    "csgo_project_install_cache.txt",
    "price_cache.tsv",
    "coordinator_runtime_last.json",
    # 5 Dec 2026: the Warm-up page's routines. An update once shipped the
    # owner's own test routines because the admin launcher kept them in the
    # game folder; the installer now treats these as the player's.
    "warmup_routines.json",
    "warmup_routines.json.new",
    "warmup_routines_tidied.txt",
    # The host's database password (never on a player's PC):
    "csgo_project_db.cfg",
    # The installer's own record of the install:
    ".cs_manifest.json",
    ".cs_filecheck.txt",
    ".cs-download",
    "CSGO Project Installer.exe",
    # The game's settings and the player's own things:
    "csgo/cfg/config.cfg",
    "csgo/cfg/video.txt",
    "csgo/cfg/autoexec.cfg",
    "csgo/cfg/csgo_project_launch.cfg",
    # NOT here, on purpose (28 Dec 2026): csgo/cfg/server_blacklist.txt, the
    # servers a player has blocked. It is on the published list, and installers
    # from before mid November delete whatever drops off that list, so leaving
    # it out would delete players' own blocked servers. Newer ones never touch
    # it. The release folder has to hold the empty one that always went out,
    # never the owner's own.
    "csgo/cs_clips",
    "csgo/cs_recordings",
    "csgo_gc/inventory.txt",
    "csgo_gc/inventory_ack.txt",
    "csgo_gc/inventory_seq.txt",
    "csgo_gc/cloud",
]
# Names, matched against every folder name and file name in a path, ignoring
# upper and lower case. "*" stands for any run of characters.
ALWAYS_EXCLUDED_NAME_PATTERNS = [
    "*.tmp",              # scratch files (csgo/demoheader.tmp)
    "*.log",              # logs of any kind
    "console.log",        # the game console log (also caught by *.log)
    "*.dmp", "*.mdmp",    # crash dumps
    "*.part",             # half-finished downloads
    "*.bak",              # backup copies...
    "*.bak_*",            # ...such as cs-clip.exe.bak_pre_cliptitles_20261004
    "*.bak.*",
    "backup_round*.txt",  # round backups the game writes during a match
    "voice_ban.dt",       # the player's own mute list
    "screenshots",        # any folder called screenshots
]
_NAME_PATTERN_RES = [
    (pat, re.compile(fnmatch.translate(pat.lower())))
    for pat in ALWAYS_EXCLUDED_NAME_PATTERNS
]


def norm_rel(path: str) -> str:
    """Normalise a relative path to forward slashes, no leading/trailing slash."""
    return (path or "").replace("\\", "/").strip("/")


def name_pattern_for(rel_path: str):
    """The built-in name pattern that rel_path falls under, or None."""
    for part in norm_rel(rel_path).lower().split("/"):
        for pat, rx in _NAME_PATTERN_RES:
            if rx.match(part):
                return pat
    return None


def merge_exclusions(excluded_paths) -> list:
    """The ticked list plus ALWAYS_EXCLUDED_PATHS, tidy and without repeats."""
    merged = {}
    for p in list(excluded_paths or []) + ALWAYS_EXCLUDED_PATHS:
        if isinstance(p, str) and norm_rel(p):
            merged.setdefault(norm_rel(p).lower(), norm_rel(p))
    return sorted(merged.values(), key=str.lower)


def excluded_lookup(excluded_paths) -> set:
    """Lowercased set used for matching. Windows paths are case-insensitive
    and the release folder is a Windows layout, so matching is too."""
    return {norm_rel(p).lower() for p in (excluded_paths or []) if norm_rel(p)}


def is_excluded(rel_path: str, lookup: set) -> bool:
    """True if rel_path is excluded outright or sits under an excluded folder."""
    if not lookup:
        return False
    parts = norm_rel(rel_path).lower().split("/")
    for i in range(len(parts)):
        if "/".join(parts[:i + 1]) in lookup:
            return True
    return False


def should_include(rel_path: str, lookup: set) -> bool:
    return not is_excluded(rel_path, lookup)


def collect_files(build_dir: str, excluded_paths=None, pattern_skipped=None):
    """Walk build_dir and return [(full_path, rel_path)] for everything that
    ships. Left out: the ticked list, ALWAYS_EXCLUDED_PATHS and the built-in
    name patterns. Excluded folders are pruned rather than walked.

    pattern_skipped, when a list is passed, is filled with (rel_path, pattern)
    for each file or folder a name pattern left out, so it can be shown.
    """
    lookup = excluded_lookup(merge_exclusions(excluded_paths))
    entries = []

    def walk_failed(err):
        # 7 Oct 2026: a folder that could not be read used to be skipped
        # without a word. Its files then dropped out of the file list, and
        # the clean-up deleted them from storage. It is now a failure.
        raise RuntimeError(
            "Could not read a folder in the release folder, so the release "
            "was stopped rather than published without it:\n%s"
            % (getattr(err, "filename", None) or err)
        )

    for root, dirs, files in os.walk(build_dir, onerror=walk_failed):
        rel_root = norm_rel(os.path.relpath(root, build_dir))
        if rel_root == ".":
            rel_root = ""
        keep = []
        for d in dirs:
            rel = (rel_root + "/" + d) if rel_root else d
            if is_excluded(rel, lookup):
                continue
            pat = name_pattern_for(d)
            if pat:
                if pattern_skipped is not None:
                    pattern_skipped.append((rel + "/", pat))
                continue
            keep.append(d)
        dirs[:] = keep
        for name in files:
            full = os.path.join(root, name)
            rel = (rel_root + "/" + name) if rel_root else name
            if not should_include(rel, lookup):
                continue
            pat = name_pattern_for(name)
            if pat:
                if pattern_skipped is not None:
                    pattern_skipped.append((rel, pat))
                continue
            entries.append((full, rel))
    entries.sort(key=lambda item: item[1].lower())
    return entries


# ---------------------------------------------------------------------------
# Public download domains
# ---------------------------------------------------------------------------
# Cloudflare "r2.dev" managed domains (pub-*.r2.dev) are DEVELOPMENT-ONLY:
# they are rate-limited and, per Cloudflare's own docs, unsupported for
# production reliability. On 2026-08-28 an expired TLS certificate on a
# pub-*.r2.dev archive endpoint broke live installs outright:
#     SSL: CERTIFICATE_VERIFY_FAILED - certificate has expired
# because a previous release had baked an r2.dev URL into release_config.json.
# Public URLs published into release_config.json must therefore point at custom
# domains mapped to the buckets, where Cloudflare manages and auto-renews the
# certificate. These are the known-good CS:GO Project production domains,
# used as defaults and shown to the developer when an r2.dev URL is detected.
CUSTOM_PATCH_BASE_URL = "https://updatedownloads.example.com"


def is_r2_dev_url(url: str) -> bool:
    """True if url is (or is under) a Cloudflare pub-*.r2.dev managed domain."""
    host = (urllib.parse.urlparse((url or "").strip()).hostname or "").lower()
    return host == "r2.dev" or host.endswith(".r2.dev")


def app_data_dir() -> str:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
            os.path.expanduser("~"), ".config"
        )
    path = os.path.join(base, "CsgoProjectManifestBuilder")
    os.makedirs(path, exist_ok=True)
    return path


def settings_path() -> str:
    return os.path.join(app_data_dir(), "settings.json")


def executable_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def human_size(n) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit)
        n /= 1024
    return "%.1f TB" % n


# ---------------------------------------------------------------------------
# Stopping, and saying where the release stands
# ---------------------------------------------------------------------------
class ReleaseCancelled(RuntimeError):
    """Raised inside the engine when the person asked for the release to stop."""


class ReleaseStopped(RuntimeError):
    """What build_release raises for any failure. The text is the reason
    followed by a plain statement of what players can and cannot see."""

    def __init__(self, reason: str, state_text: str, cancelled: bool = False):
        super().__init__("%s\n\nWHERE THE RELEASE STANDS: %s" % (reason, state_text))
        self.reason = reason
        self.state_text = state_text
        self.cancelled = cancelled


# Says in words how far a release got when it was stopped.
def release_state_text(state: dict) -> str:
    if state.get("dry_run"):
        return "This was a dry run. Nothing was changed on R2."
    stage = state.get("stage", "start")
    version = state.get("version", "")
    if stage == "start":
        return "Nothing was uploaded. Players see no change."
    if stage == "uploading":
        return ("Players see no change: the published file list and release "
                "settings were not touched. Anything already uploaded stays "
                "in storage and is reused, so running the release again "
                "carries on from here without uploading it twice.")
    if stage == "manifest_live":
        return ("The new file list IS live: players who update now get "
                "version %s. The release settings file was NOT updated, so it "
                "still shows the old version, and updates through Lithuania "
                "do not work until it fits. Run the release again to finish "
                "it. Nothing will be uploaded twice." % version)
    if stage == "config_live":
        return ("Version %s is fully live. Only the clean-up of old files in "
                "storage did not finish; the next release does it." % version)
    return "Unknown - check the log above."


# ---------------------------------------------------------------------------
# Hashing, and the hash cache
# ---------------------------------------------------------------------------
def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK_SIZE), b""):
            h.update(chunk)
    return h.hexdigest()


def r2_key_for(digest: str) -> str:
    return "files/%s/%s/%s.gz" % (digest[0:2], digest[2:4], digest)


# 7 Oct 2026: the hash cache. Every release used to read all 34 GB of the
# game again just to work out the sha256 of files that had not changed. The
# cache remembers, for each file, its size, its modified time and its sha256.
# A file is only skipped when BOTH its size and its modified time are exactly
# what they were, and the cached entry was made at least two seconds after
# that modified time (so a file changed twice within one tick of the clock is
# never trusted). Anything else is read again. "Re-check everything" ignores
# the cache for one run. Any file that is actually uploaded is hashed again
# while it is compressed, cache or not, so the cache can never put the wrong
# content under a name in storage.
HASH_CACHE_FILENAME = "hash_cache.json"
HASH_CACHE_MIN_AGE_NS = 2 * 1000 * 1000 * 1000
HASH_CACHE_MAX_FOLDERS = 4
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def hash_cache_path() -> str:
    return os.path.join(app_data_dir(), HASH_CACHE_FILENAME)


def _hash_cache_folder_key(build_dir: str) -> str:
    return os.path.normcase(os.path.abspath(build_dir))


def load_hash_cache(build_dir: str) -> dict:
    """{rel_path_lowercase: [size, mtime_ns, sha256, checked_at_ns]} for this
    release folder. Anything unreadable just means an empty cache."""
    try:
        with open(hash_cache_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        folder = data.get("folders", {}).get(_hash_cache_folder_key(build_dir), {})
        entries = folder.get("files", {})
        return entries if isinstance(entries, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


# Remembers the fingerprints of files, so unchanged files are not read again.
def save_hash_cache(build_dir: str, entries: dict) -> None:
    path = hash_cache_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("folders"), dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    folders = data.get("folders", {})
    folders[_hash_cache_folder_key(build_dir)] = {
        "saved_at": time.time(), "files": entries,
    }
    # Only the few most recently used release folders are kept.
    newest = sorted(folders.items(), key=lambda kv: kv[1].get("saved_at", 0),
                    reverse=True)[:HASH_CACHE_MAX_FOLDERS]
    data = {"schema_version": 1, "folders": dict(newest)}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def hash_one_file(full_path: str, rel_path: str, cache: dict, recheck_all: bool):
    """Returns (sha256, size, came_from_cache, cache_entry)."""
    st = os.stat(full_path)
    size, mtime = st.st_size, st.st_mtime_ns
    entry = cache.get(rel_path.lower()) if cache else None
    if (not recheck_all and isinstance(entry, list) and len(entry) == 4
            and entry[0] == size and entry[1] == mtime
            and isinstance(entry[3], int) and entry[3] - mtime >= HASH_CACHE_MIN_AGE_NS
            and isinstance(entry[2], str) and _HEX64.match(entry[2])):
        return entry[2], size, True, entry

    checked_at = time.time_ns()
    h = hashlib.sha256()
    read = 0
    with open(full_path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK_SIZE), b""):
            h.update(chunk)
            read += len(chunk)
    after = os.stat(full_path)
    if read != size or after.st_size != size or after.st_mtime_ns != mtime:
        raise RuntimeError(
            "This file changed while it was being read, so the release was "
            "stopped:\n%s\nClose the game and the launcher (or whatever is "
            "writing to it) and run the release again." % full_path
        )
    digest = h.hexdigest()
    return digest, size, False, [size, mtime, digest, checked_at]


# ---------------------------------------------------------------------------
# Talking to R2
# ---------------------------------------------------------------------------
# Cloudflare R2 answers "429 Too Many Requests" (and now and then a 5xx) when
# it is asked too much too quickly. boto3's own retries do not cover a bare
# 429 on a HeadObject, so before 7 October 2026 one such answer ended the
# whole release. These are waited out and tried again instead.
R2_BUSY_CODES = (
    "429", "TooManyRequests", "TooManyRequestsException", "SlowDown",
    "Throttling", "ThrottlingException", "RequestThrottled",
    "500", "502", "503", "504", "InternalError", "ServiceUnavailable",
    "RequestTimeout",
)
R2_BUSY_WAITS = (2, 4, 8, 15, 30, 60, 60)
# upload_file wraps the real error in one that only carries text, so these
# are looked for in the text. 7 Oct 2026 (round 2): ServiceUnavailable,
# InternalError, RequestTimeout and TooManyRequests were missing here, so an
# upload that hit one of them was not tried again.
R2_BUSY_TEXT_MARKERS = (
    "(429)", "Too Many Requests", "TooManyRequests", "SlowDown",
    "(500)", "(502)", "(503)", "(504)", "Throttl",
    "ServiceUnavailable", "InternalError", "RequestTimeout",
)
_sleep = time.sleep


def r2_is_busy_error(exc) -> bool:
    if isinstance(exc, ReleaseCancelled):
        return False
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = str(response.get("Error", {}).get("Code", ""))
        status = str(response.get("ResponseMetadata", {}).get("HTTPStatusCode", ""))
        return code in R2_BUSY_CODES or status in R2_BUSY_CODES
    text = str(exc)
    return any(marker in text for marker in R2_BUSY_TEXT_MARKERS)


def with_r2_retries(action):
    """Run one R2 request, waiting and trying again while R2 says it is busy.
    At most len(R2_BUSY_WAITS) more tries, then the error is passed on."""
    for attempt in range(len(R2_BUSY_WAITS) + 1):
        try:
            return action()
        except Exception as exc:
            if attempt >= len(R2_BUSY_WAITS) or not r2_is_busy_error(exc):
                raise
            _sleep(R2_BUSY_WAITS[attempt] + random.uniform(0, 1.5))


def _error_code(exc) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", ""))
    return ""


NOT_FOUND_CODES = ("404", "NoSuchKey", "NotFound")


def make_s3_client(endpoint: str, access_key: str, secret_key: str):
    return boto3.client(
        "s3",
        endpoint_url=endpoint.rstrip("/"),
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(
            signature_version="s3v4",
            retries={"max_attempts": 5, "mode": "standard"},
        ),
        region_name="auto",
    )


def list_existing_keys(s3, bucket: str) -> dict:
    """Every object already under files/, as {key: size}, fetched 1000 at a
    time.

    One listing replaces a separate "is it there?" request for every file in
    the release (about 8,500 of them), which is what R2 was refusing.
    """
    keys = {}
    token = None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": "files/"}
        if token:
            kwargs["ContinuationToken"] = token
        page = with_r2_retries(lambda: s3.list_objects_v2(**kwargs))
        for obj in page.get("Contents", []):
            keys[obj["Key"]] = obj.get("Size", 0)
        if not page.get("IsTruncated"):
            return keys
        token = page.get("NextContinuationToken")
        if not token:
            return keys


def object_size(s3, bucket: str, key: str):
    """Size in bytes of an object, or None when it is not there."""
    try:
        head = with_r2_retries(lambda: s3.head_object(Bucket=bucket, Key=key))
        try:
            return int((head or {}).get("ContentLength", 0) or 0)
        except (TypeError, ValueError):
            return 0
    except ClientError as exc:
        error = exc.response.get("Error", {})
        code = str(error.get("Code", ""))
        message = str(error.get("Message", ""))

        if code in NOT_FOUND_CODES:
            return None

        if code in ("403", "AccessDenied", "Forbidden"):
            raise RuntimeError(
                "R2 access denied while checking an existing object. "
                "The Access Key/Secret may be wrong, expired, or the token "
                "does not have Object Read permission on bucket '%s'. "
                "Your R2 API token needs Object Read & Write for this bucket."
                % bucket
            )

        raise RuntimeError(
            "R2 HeadObject failed (%s): %s" % (code or "unknown", message or str(exc))
        )


def object_exists(s3, bucket: str, key: str) -> bool:
    return object_size(s3, bucket, key) is not None


def gzip_level_for(rel_path: str, gzip_level: int) -> int:
    ext = os.path.splitext(rel_path)[1].lower()
    if ext in ALREADY_COMPRESSED_EXTENSIONS:
        return min(gzip_level, ALREADY_COMPRESSED_GZIP_LEVEL)
    return gzip_level


def gzip_to_file_checked(full_path: str, temp_name: str, gzip_level: int,
                         expected_sha256: str) -> None:
    """Compress full_path into temp_name, and make sure what was compressed is
    the same content that was hashed a moment ago.

    7 Oct 2026: the file used to be read once for its sha256 and then read
    again to be compressed, with nothing checking the two matched. A file
    that changed in between (the game or launcher still open and writing to
    it) was stored on R2 under the name of the OLD content, so every player's
    download of it failed its check, and later releases saw that name as
    "already there" and never replaced it. Now the release stops instead.
    """
    h = hashlib.sha256()
    with open(full_path, "rb") as src, gzip.open(
        temp_name, "wb", compresslevel=gzip_level
    ) as dst:
        for chunk in iter(lambda: src.read(CHUNK_SIZE), b""):
            h.update(chunk)
            dst.write(chunk)
    if h.hexdigest() != expected_sha256:
        raise RuntimeError(
            "This file is not what it was when it was checked a moment ago, "
            "so nothing was uploaded for it:\n%s\nClose the game and the "
            "launcher (or whatever is writing to it) and run the release "
            "again. If nothing is writing to it, tick 'Re-check every file' "
            "(command line: --recheck-all) and run it again." % full_path
        )


# Packs a file and sends it.
def upload_compressed_file(s3, bucket: str, full_path: str, key: str,
                           gzip_level: int, temp_dir: str,
                           expected_sha256: str):
    """
    Stream-compress to a temporary file instead of reading a potentially
    multi-GB game file into RAM, then upload that temporary gzip object.
    """
    handle, temp_name = tempfile.mkstemp(prefix="up_", suffix=".gz", dir=temp_dir)
    os.close(handle)
    try:
        gzip_to_file_checked(full_path, temp_name, gzip_level, expected_sha256)
        with_r2_retries(lambda: s3.upload_file(
            temp_name,
            bucket,
            key,
            ExtraArgs={
                # Deliberately NOT setting ContentEncoding: gzip here. That
                # header means "this body is gzip-encoded for HTTP
                # transport" - compliant proxies/CDNs (Cloudflare in front
                # of R2 public URLs included) will then transparently
                # decompress it for any client that didn't advertise
                # `Accept-Encoding: gzip`, since the installer manually
                # gzip-decodes the payload itself and never asked for
                # transport compression. Left set, the installer ends up
                # receiving the already-decompressed raw file and then
                # fails trying to gzip-decompress it a second time
                # ("Not a gzipped file"). Advertising it as an opaque
                # octet-stream instead means it always arrives byte-for-
                # byte as uploaded.
                "ContentType": "application/octet-stream",
            },
        ))
    finally:
        try:
            os.remove(temp_name)
        except OSError:
            pass


def fetch_published_json(s3, bucket: str, key: str, log, strict: bool = False):
    """The JSON object published at key, or None when there is none.

    7 Oct 2026: "it is not there yet" and "R2 could not be asked just now"
    used to be treated the same, and a passing network error made a release
    carry on as if nothing was published. With strict=True only a real "not
    found" counts as nothing published; anything else stops the release
    before it uploads a thing.
    """
    try:
        obj = with_r2_retries(lambda: s3.get_object(Bucket=bucket, Key=key))
        data = json.loads(obj["Body"].read().decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception as exc:
        if strict and _error_code(exc) not in NOT_FOUND_CODES:
            raise RuntimeError(
                "Could not read the %s that is published now (%s). Nothing "
                "has been uploaded. Try again in a minute." % (key, exc)
            )
        log("Note: could not fetch the published %s (%s)." % (key, exc))
    return None


# Fields of release_config.json that are not worked out by this tool: the
# newer installer's version, address and checksum, the help and Discord
# addresses. A release carries them over from the published file; before
# 27 September 2026 every release dropped them.
CARRIED_CONFIG_KEYS = (
    "installer_version", "installer_url", "installer_urls", "installer_sha256",
    "help_url", "discord_invite_url", "full_archive_public_mirrors",
    # The old full download, for installers from before 28 Dec 2026.
    "full_archive_url", "full_archive_urls", "full_archive_key", "full_archive_bucket",
    "full_archive_sha256", "full_archive_size",
)
# 7 Oct 2026: these three can now be typed into the window (or given on the
# command line) instead of editing release_config.json by hand and uploading
# it. A value typed in replaces the published one; left blank, the published
# one is kept.
INSTALLER_CONFIG_KEYS = ("installer_version", "installer_url", "installer_sha256")


def fetch_existing_release_config(s3, patch_bucket: str, log, strict: bool = False):
    """The currently-published release_config.json: its installer fields and the
    old full download's are carried on."""
    return fetch_published_json(s3, patch_bucket, "release_config.json", log, strict)


def clean_config_overrides(overrides) -> dict:
    """Check the installer fields typed in by hand. A wrong value is worse
    than a missing one, so anything that does not look right stops the
    release before it starts."""
    out = {}
    for key, value in (overrides or {}).items():
        value = (value or "").strip() if isinstance(value, str) else value
        if not value:
            continue
        if key == "installer_version":
            if not re.match(r"^\d+(\.\d+)*$", value):
                raise RuntimeError(
                    "Installer version must be digits and dots, for example "
                    "0.0.1 (got: %s)." % value)
        elif key == "installer_url":
            if urllib.parse.urlparse(value).scheme.lower() != "https":
                raise RuntimeError(
                    "Installer download address must start with https:// "
                    "(got: %s)." % value)
        elif key == "installer_sha256":
            value = value.lower()
            if not _HEX64.match(value):
                raise RuntimeError(
                    "Installer checksum must be the 64-character SHA-256 "
                    "that BUILD INSTALLER.bat shows (letters a-f and digits "
                    "only).")
        elif key not in CARRIED_CONFIG_KEYS:
            raise RuntimeError("Unknown release setting: %s" % key)
        out[key] = value
    return out


def version_tuple(version: str):
    parts = re.findall(r"\d+", version or "")
    return tuple(int(p) for p in parts) if parts else None


# ---------------------------------------------------------------------------
# Comparing with what is published, and cleaning up
# ---------------------------------------------------------------------------
# New files in these folders (directly in them, not deeper) are worth a
# second look: it is where the game and the launcher drop files while they
# run. "" is the top of the release folder.
WATCHED_FOLDERS_FOR_NEW_FILES = {"", "csgo", "csgo_gc", "csgo/cfg"}


def compare_with_published(files, previous_manifest):
    """Returns (previous_by_lowercase_path, new_paths, removed_paths)."""
    previous = {}
    for entry in (previous_manifest or {}).get("files", []) or []:
        if isinstance(entry, dict) and entry.get("path"):
            previous[norm_rel(entry["path"]).lower()] = entry
    now = {rel.lower(): rel for _full, rel in files}
    new = sorted((rel for low, rel in now.items() if low not in previous),
                 key=str.lower)
    removed = sorted((previous[low]["path"] for low in previous if low not in now),
                     key=str.lower)
    return previous, new, removed


def unusual_new_files(new_paths, previous: dict) -> list:
    previous_tops = {p.split("/")[0] for p in previous if "/" in p}
    out = []
    for rel in new_paths:
        low = rel.lower()
        folder = low.rsplit("/", 1)[0] if "/" in low else ""
        top = low.split("/")[0] if "/" in low else ""
        if folder in WATCHED_FOLDERS_FOR_NEW_FILES or (top and top not in previous_tops):
            out.append(rel)
    return out


def _log_some(log, title, items, limit=200):
    log(title)
    for item in items[:limit]:
        log("    " + item)
    if len(items) > limit:
        log("    ... and %d more" % (len(items) - limit))


# Clean-up asks first when it would delete more than this share of what is
# stored (and more than a handful).
CLEANUP_ASK_SHARE = 0.20
CLEANUP_ASK_MIN = 20


# Removes files that no release needs any more.
def prune_orphaned_objects(s3, patch_bucket: str, manifest_files: list,
                            dry_run: bool, log, keep_keys=None,
                            confirm_cb=None):
    """Delete content-addressed objects under files/ that nothing needs.

    Nothing ever garbage-collected these before: every release only ever
    ADDED objects (new/changed files by hash). Left unchecked, the patch
    bucket grows by roughly a full version's worth of unique content on
    every single release, forever - this is what caused the "updates" bucket
    to jump from ~17GB to ~37GB after one release.

    7 Oct 2026, three safety changes:
      * keep_keys: the objects of the release that was live until a moment
        ago are kept for one more release, so a player who is part-way
        through an update on the old file list does not hit missing files.
      * If more than about a fifth of what is stored would go, it asks
        first. That is what a release from the wrong or a half-copied folder
        looks like, and before this it emptied most of the bucket at once.
      * R2 reports per-file failures in the answer to a delete request even
        when the request itself worked. They were never read; now they are
        logged and counted.
    """
    referenced_keys = {r2_key_for(f["sha256"]) for f in manifest_files}
    referenced_keys.update(keep_keys or ())

    stored = list_existing_keys(s3, patch_bucket)
    to_delete = [k for k in stored if k not in referenced_keys]
    reclaimed_bytes = sum(stored[k] or 0 for k in to_delete)

    if not to_delete:
        log("Storage cleanup: no old files to remove.")
        return

    log(
        "Storage cleanup: %d old object(s) no longer needed (%.2f MB) out of "
        "%d stored%s."
        % (len(to_delete), reclaimed_bytes / (1024 * 1024), len(stored),
           " - would be removed (dry run)" if dry_run else "")
    )
    if dry_run:
        return

    if len(to_delete) > CLEANUP_ASK_MIN and \
            len(to_delete) > CLEANUP_ASK_SHARE * len(stored):
        message = (
            "The clean-up wants to delete %d of the %d files in storage "
            "(%d%%, %s).\n\n"
            "That is a lot for one release. It is normal after a very large "
            "update, but it is also what happens when the release folder "
            "was the wrong one or was only half copied.\n\n"
            "Delete them? (Answering No keeps them; the release itself is "
            "already published and is not affected.)"
            % (len(to_delete), len(stored),
               round(100.0 * len(to_delete) / len(stored)),
               human_size(reclaimed_bytes))
        )
        if not _ask(confirm_cb, log, "large_cleanup", message):
            log("Storage cleanup: skipped. Nothing was deleted.")
            return

    # S3-compatible batch delete caps at 1000 keys per request.
    failed = 0
    for i in range(0, len(to_delete), 1000):
        batch = to_delete[i:i + 1000]
        response = with_r2_retries(lambda: s3.delete_objects(
            Bucket=patch_bucket,
            Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True},
        ))
        errors = (response or {}).get("Errors") or []
        for err in errors[:10]:
            log("Storage cleanup: could not delete %s (%s: %s)" % (
                err.get("Key", "?"), err.get("Code", "?"), err.get("Message", "")))
        if len(errors) > 10:
            log("Storage cleanup: ... and %d more that could not be deleted."
                % (len(errors) - 10))
        failed += len(errors)
    log("Storage cleanup: removed %d old object(s)%s." % (
        len(to_delete) - failed,
        (", %d could not be removed and are left for next time" % failed)
        if failed else ""))


def _ask(confirm_cb, log, key: str, message: str) -> bool:
    log("QUESTION (%s): %s" % (key, message.replace("\n\n", " ").replace("\n", " ")))
    if confirm_cb is None:
        log("ANSWER: no (there is no one to ask).")
        return False
    answer = bool(confirm_cb(key, message))
    log("ANSWER: %s" % ("yes" if answer else "no"))
    return answer


# ---------------------------------------------------------------------------
# The release itself
# ---------------------------------------------------------------------------
def build_release(build_dir: str, version: str, patch_bucket: str,
                  endpoint: str, patch_base_url: str,
                  access_key: str, secret_key: str, workers: int,
                  gzip_level: int, dry_run: bool,
                  excluded_paths=None,
                  log_cb=None, progress_cb=None,
                  confirm_cb=None, cancel_cb=None,
                  recheck_all: bool = False,
                  config_overrides=None, output_dir: str = None):
    """Build and publish one release. Returns (manifest, release_config).

    Any failure is raised as ReleaseStopped, whose text ends with a plain
    statement of where the release stands (what players can see).
    """
    state = {"stage": "start", "dry_run": bool(dry_run), "version": version.strip()}
    try:
        return _build_release(
            state, build_dir, version, patch_bucket, endpoint,
            patch_base_url, access_key, secret_key, workers, gzip_level,
            dry_run, excluded_paths, log_cb, progress_cb, confirm_cb,
            cancel_cb, recheck_all, config_overrides, output_dir)
    except ReleaseStopped:
        raise
    except Exception as exc:
        raise ReleaseStopped(
            str(exc), release_state_text(state),
            cancelled=isinstance(exc, ReleaseCancelled)) from exc


# The whole build: compares, uploads what changed, and only then changes the
# list players read.
def _build_release(state, build_dir, version, patch_bucket, endpoint,
                   patch_base_url, access_key, secret_key, workers, gzip_level,
                   dry_run, excluded_paths, log_cb, progress_cb, confirm_cb,
                   cancel_cb, recheck_all, config_overrides, output_dir):
    if boto3 is None:
        raise RuntimeError(
            "boto3 is not installed. Run the build script once and let it "
            "install the required dependencies."
        )
    version = (version or "").strip()
    patch_bucket = (patch_bucket or "").strip()
    if not os.path.isdir(build_dir):
        raise RuntimeError("Release folder does not exist:\n%s" % build_dir)
    if not version:
        raise RuntimeError("Version number is required.")
    if not patch_bucket:
        raise RuntimeError("Patch R2 bucket name is required.")
    if not (endpoint or "").strip():
        raise RuntimeError("R2 S3 endpoint is required.")
    if not (access_key or "").strip() or not (secret_key or "").strip():
        raise RuntimeError("R2 Access Key ID and Secret Access Key are required.")
    if not (patch_base_url or "").strip():
        raise RuntimeError(
            "Patch public URL is required so the installer can fetch "
            "manifest.json, release_config.json, and incremental files."
        )
    for _label, _pub in (("Patch public URL", patch_base_url),):
        if urllib.parse.urlparse(_pub.strip()).scheme.lower() != "https":
            raise RuntimeError(
                "%s must be a full https:// URL (got: %s). The installer only "
                "downloads over HTTPS." % (_label, _pub.strip() or "<empty>")
            )
    if workers < 1 or workers > 32:
        raise RuntimeError("Workers must be between 1 and 32.")
    if gzip_level < 1 or gzip_level > 9:
        raise RuntimeError("Gzip level must be between 1 and 9.")
    config_overrides = dict(config_overrides or {})
    overrides = clean_config_overrides(config_overrides)
    valve_stays_out.check_lists()

    ticked_paths = sorted(
        {norm_rel(p) for p in (excluded_paths or []) if norm_rel(p)},
        key=str.lower,
    )
    excluded_paths = merge_exclusions(ticked_paths)
    out_dir = output_dir or executable_dir()

    def log(msg):
        if log_cb:
            log_cb(msg)

    def check_cancel():
        if cancel_cb and cancel_cb():
            raise ReleaseCancelled("Stopped because you asked.")

    def progress(done, total, label):
        if progress_cb:
            progress_cb(done, total, label)

    s3 = make_s3_client(endpoint, access_key, secret_key)

    log("Release folder: " + build_dir)
    log("Version: " + version)
    log("Patch R2 bucket: " + patch_bucket)
    log("Patch public URL: " + patch_base_url.rstrip("/"))
    for _label, _pub in (("Patch public URL", patch_base_url),):
        if is_r2_dev_url(_pub):
            log("WARNING: %s (%s) is a Cloudflare r2.dev development endpoint. "
                "r2.dev is rate-limited and unsupported for production (it has "
                "broken installs before via timeouts and an expired cert). "
                "Use the custom domain instead (%s)."
                % (_label, _pub.strip(), CUSTOM_PATCH_BASE_URL))
    log("Workers: %d | gzip level: %d (level %d for files that are already "
        "compressed)" % (workers, gzip_level,
                         min(gzip_level, ALREADY_COMPRESSED_GZIP_LEVEL)))
    if dry_run:
        log("DRY RUN: no R2 objects, manifest or release config will be uploaded.")

    # ---- 1. What is published now -------------------------------------
    # Read before anything is uploaded. In a real run a failure to read
    # stops the release here with nothing changed.
    previous_config = fetch_existing_release_config(
        s3, patch_bucket, log, strict=not dry_run)
    previous_manifest = fetch_published_json(
        s3, patch_bucket, "manifest.json", log, strict=not dry_run)
    published_version = str(
        (previous_manifest or {}).get("version")
        or (previous_config or {}).get("version") or "")
    if published_version:
        log("Published now: version %s (%d files)." % (
            published_version, len((previous_manifest or {}).get("files", []) or [])))
    else:
        log("Nothing is published yet (or it could not be read in this dry run).")

    # ---- 2. Checks that need no upload ---------------------------------
    installer_fields = {}
    for key in INSTALLER_CONFIG_KEYS:
        value = overrides.get(key) or (previous_config or {}).get(key)
        if value:
            installer_fields[key] = value
    if installer_fields and len(installer_fields) != len(INSTALLER_CONFIG_KEYS):
        missing = [k for k in INSTALLER_CONFIG_KEYS if k not in installer_fields]
        if any(k in overrides for k in INSTALLER_CONFIG_KEYS):
            raise RuntimeError(
                "The installer version, download address and checksum go "
                "together. Still missing: %s. Fill in all three, or clear "
                "all three to leave the published ones as they are."
                % ", ".join(missing))

    # 7 Oct 2026: a version number that did not go up used to be published
    # without a word.
    if published_version and not dry_run:
        new_v, old_v = version_tuple(version), version_tuple(published_version)
        not_higher = (new_v <= old_v) if (new_v and old_v) \
            else (version == published_version)
        if not_higher:
            if not _ask(confirm_cb, log, "version_not_higher", (
                    "Version %s is not higher than the published version "
                    "(%s).\n\nPlayers and the launcher tell releases apart "
                    "by this number. Publish with %s anyway?"
                    % (version, published_version, version))):
                raise ReleaseCancelled(
                    "Stopped: the version number was not raised.")

    pattern_skipped = []
    files = collect_files(build_dir, ticked_paths, pattern_skipped)
    if not files:
        raise RuntimeError(
            "No release files were found in the selected folder. "
            "(Check the exclusion list - it may be excluding everything.)"
        )
    log("Found %d release files." % len(files))

    # The exclusion list is the one thing about a release that is easy to get
    # wrong and impossible to see afterwards, so it goes in the log verbatim.
    always_low = {p.lower() for p in ALWAYS_EXCLUDED_PATHS}
    if ticked_paths:
        log("Excluded from this release (%d entr%s, chosen in the picker):"
            % (len(ticked_paths), "y" if len(ticked_paths) == 1 else "ies"))
        for path in ticked_paths:
            missing = "" if os.path.exists(os.path.join(build_dir, path)) \
                else "   [not present in this build]"
            log("    - " + path + missing)
    else:
        log("WARNING: nothing is ticked in the picker. Apart from the "
            "built-in rules below, EVERY file in the release folder will be "
            "listed and shipped. If this folder has ever had the launcher "
            "run in it, that includes the WebView2 EBWebView profile and "
            "this machine's own csgo_gc inventory. Use 'Choose excluded "
            "files...' -> 'Add recommended' if that is not what you want.")
    log("Always left out (built in): " + ", ".join(
        [p for p in excluded_paths if p.lower() in always_low]
        + ALWAYS_EXCLUDED_NAME_PATTERNS))
    if pattern_skipped:
        _log_some(log, "Left out by a built-in name rule in this folder (%d):"
                  % len(pattern_skipped),
                  ["%s   [%s]" % item for item in pattern_skipped])

    # 7 Oct 2026: show what is new and what goes, against what is published,
    # before anything is uploaded.
    previous_files, new_paths, removed_paths = compare_with_published(
        files, previous_manifest)
    removed_paths = valve_stays_out.not_really_gone(removed_paths)
    if previous_manifest:
        log("Against the published list: %d new file(s), %d to be removed "
            "from players' PCs." % (len(new_paths), len(removed_paths)))
        if new_paths:
            _log_some(log, "New files:", new_paths)
        if removed_paths:
            lookup = excluded_lookup(excluded_paths)
            _log_some(log, "No longer listed (the installer removes these "
                      "from players' PCs on their next update):", [
                          p + ("   [left out by a built-in rule or the "
                               "ticked list]"
                               if (is_excluded(p, lookup) or name_pattern_for(p))
                               else "   [not in the release folder]")
                          for p in removed_paths])
        if not dry_run:
            odd = unusual_new_files(new_paths, previous_files)
            if odd:
                shown = "\n".join("  " + p for p in odd[:25])
                if len(odd) > 25:
                    shown += "\n  ... and %d more (see the log)" % (len(odd) - 25)
                if not _ask(confirm_cb, log, "new_unusual_files", (
                        "%d new file(s) are in places where the game and the "
                        "launcher drop files while they run (the top folder, "
                        "csgo, csgo\\cfg, csgo_gc) or in a top folder that "
                        "was never published before:\n\n%s\n\n"
                        "Every player will get these. If any of them is not "
                        "meant to ship, answer No and tick it in 'Choose "
                        "excluded files...'.\n\nPublish them?"
                        % (len(odd), shown))):
                    raise ReleaseCancelled(
                        "Stopped: new files were not approved.")
            limit = max(20, int(0.02 * len(previous_files)))
            if len(removed_paths) > limit:
                drop = 100.0 * (len(previous_files) - len(files)) / max(len(previous_files), 1)
                shown = "\n".join("  " + p for p in removed_paths[:15])
                if len(removed_paths) > 15:
                    shown += "\n  ... and %d more (see the log)" % (len(removed_paths) - 15)
                warning = ""
                if len(files) < 0.8 * len(previous_files):
                    warning = (
                        "WARNING: this release has %d files and the "
                        "published one has %d (%.0f%% fewer). That usually "
                        "means the wrong release folder, or one that was "
                        "only half copied.\n\n"
                        % (len(files), len(previous_files), drop))
                if not _ask(confirm_cb, log, "many_removed", (
                        "%s%d file(s) that are published now are not in this "
                        "release. The installer will DELETE them from every "
                        "player's PC:\n\n%s\n\nIs that right?"
                        % (warning, len(removed_paths), shown))):
                    raise ReleaseCancelled(
                        "Stopped: the removals were not approved.")

    check_cancel()

    # ---- 3. Hash every file --------------------------------------------
    started = time.monotonic()
    cache = {} if recheck_all else load_hash_cache(build_dir)
    if recheck_all:
        log("Re-check everything: every file is being read again.")
    new_cache = {}
    manifest_files = [None] * len(files)
    from_cache = 0
    done = 0

    def hash_work(item):
        check_cancel()
        full, rel = item
        return hash_one_file(full, rel, cache, recheck_all)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(hash_work, item): index
                   for index, item in enumerate(files)}
        try:
            for future in as_completed(futures):
                index = futures[future]
                digest, size, cached, cache_entry = future.result()
                full, rel = files[index]
                manifest_files[index] = {
                    "path": rel, "sha256": digest, "size": size,
                    "r2_key": r2_key_for(digest),
                }
                new_cache[rel.lower()] = cache_entry
                from_cache += 1 if cached else 0
                done += 1
                progress(done, len(files), "Checking files")
        except BaseException:
            # When one file fails, the files not yet started are dropped at
            # once instead of the whole folder still being read.
            for pending in futures:
                pending.cancel()
            raise
    try:
        save_hash_cache(build_dir, new_cache)
    except OSError as exc:
        log("Note: the hash cache could not be saved (%s). The next release "
            "will read every file again." % exc)
    # Whatever is exactly Valve's comes from the player's Steam, never from us.
    def approve(key, question):
        if not dry_run and not _ask(confirm_cb, log, key, question):
            raise ReleaseCancelled("Stopped: files that were Valve's were not approved as ours.")
        if dry_run:
            log("A real release will ask this and stop without a yes: " + question)

    valve_stays_out.mark(files, manifest_files, previous_files, log, approve)
    hash_seconds = time.monotonic() - started
    total_bytes = sum(f["size"] for f in manifest_files)
    log("Checked %d files (%s) in %.1fs: %d read, %d unchanged since last "
        "time and taken from the hash cache."
        % (len(files), human_size(total_bytes), hash_seconds,
           len(files) - from_cache, from_cache))
    if previous_files:
        changed = [f["path"] for f in manifest_files
                   if f["path"].lower() in previous_files
                   and previous_files[f["path"].lower()].get("sha256") != f["sha256"]]
        log("Changed since the published release: %d file(s)." % len(changed))
        if changed:
            _log_some(log, "Changed files:", changed)

    # What R2 already holds: one listing instead of asking about every file.
    existing_keys = None
    try:
        existing_keys = list_existing_keys(s3, patch_bucket)
    except Exception as exc:
        if dry_run:
            log("Note: could not list the files already on R2 (%s)." % exc)
        else:
            log("Note: could not list the files already on R2 (%s). "
                "Checking each file one by one instead." % exc)

    # 7 Oct 2026: the same content under more than one path (1,244 cases in
    # the 7 Oct list) is uploaded once, not once per path.
    first_path_for_key = {}
    for (full, rel), entry in zip(files, manifest_files):
        if not valve_stays_out.may_upload(entry):
            continue
        first_path_for_key.setdefault(entry["r2_key"], (full, rel, entry))
    if existing_keys is not None:
        to_upload = [k for k in first_path_for_key if k not in existing_keys]
        log("R2 already holds %d file(s). To upload: %d new or changed "
            "file(s), %s before compression."
            % (len(existing_keys), len(to_upload),
               human_size(sum(first_path_for_key[k][2]["size"] for k in to_upload))))
    else:
        to_upload = list(first_path_for_key)
    check_cancel()

    # ---- 5. Upload new or changed files ------------------------------
    uploaded_count = 0
    uploaded_bytes = 0
    temp_dir = tempfile.mkdtemp(prefix="cs_manifest_")
    try:
        if not dry_run and to_upload:
            state["stage"] = "uploading"

            def upload_work(key):
                check_cancel()
                full, rel, entry = first_path_for_key[key]
                if existing_keys is None and object_exists(s3, patch_bucket, key):
                    return entry, False
                upload_compressed_file(
                    s3, patch_bucket, full, key,
                    gzip_level_for(rel, gzip_level), temp_dir, entry["sha256"])
                return entry, True

            done = 0
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(upload_work, key) for key in to_upload]
                try:
                    for future in as_completed(futures):
                        entry, uploaded = future.result()
                        done += 1
                        if uploaded:
                            uploaded_count += 1
                            uploaded_bytes += entry["size"]
                        progress(done, len(to_upload), "Uploading new files")
                        if uploaded and (uploaded_count <= 50 or done % 25 == 0
                                         or done == len(to_upload)):
                            log("[%d/%d] %s [UPLOADED]" % (done, len(to_upload), entry["path"]))
                except BaseException:
                    for pending in futures:
                        pending.cancel()
                    raise
        elif dry_run:
            log("Dry run: %d file(s) would be uploaded." % (
                len(to_upload) if existing_keys is not None else 0))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    check_cancel()

    # ---- 6. manifest.json ----------------------------------------------
    manifest = {
        "schema_version": 1,
        "version": version,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "file_count": len(manifest_files),
        # Recorded so a later release (or anyone auditing one) can see
        # exactly what was held back, without guessing from the file list.
        "excluded_paths": excluded_paths,
        # 7 Oct 2026: the built-in name rules that were applied, and what
        # they left out in this run.
        "excluded_patterns": list(ALWAYS_EXCLUDED_NAME_PATTERNS),
        "pattern_excluded_found": [item[0] for item in pattern_skipped],
        # 28 Dec 2026: Valve's own files are marked in this list ("from_csgo").
        # The installer refuses a list without this line.
        "valve_marked": True,
        "files": manifest_files,
    }
    manifest_bytes = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
    local_manifest_path = os.path.join(out_dir, "manifest.json")
    with open(local_manifest_path, "wb") as f:
        f.write(manifest_bytes)
    log("Wrote local manifest: " + local_manifest_path)

    if not dry_run:
        with_r2_retries(lambda: s3.put_object(
            Bucket=patch_bucket,
            Key="manifest.json",
            Body=manifest_bytes,
            ContentType="application/json",
            CacheControl="no-cache, no-store, must-revalidate",
        ))
        state["stage"] = "manifest_live"
        log("Uploaded manifest.json to patch R2 bucket. Version %s is now "
            "what players update to." % version)
    else:
        log("Dry run: manifest was NOT uploaded.")

    # ---- 7. release_config.json ----------------------------------------
    release_config = {
        "schema_version": 1,
        "product": "CS:GO Project",
        "patch_base_url": patch_base_url.rstrip("/"),
        "manifest_url": patch_base_url.rstrip("/") + "/manifest.json",
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "version": version,
    }
    carried = []
    for key in CARRIED_CONFIG_KEYS:
        if previous_config and key in previous_config and key not in release_config:
            release_config[key] = previous_config[key]
            carried.append(key)
    if carried:
        log("Kept from the published release_config.json: " + ", ".join(carried))
    for key, value in overrides.items():
        if release_config.get(key) != value:
            log("Set by hand for this release: %s" % key)
        release_config[key] = value
    if all(release_config.get(k) for k in INSTALLER_CONFIG_KEYS):
        log("Installer offered to players: version %s at %s" % (
            release_config["installer_version"], release_config["installer_url"]))
    else:
        log("NOTE: no newer installer is offered to players - the installer "
            "version, address and checksum are not set. Fill in the three "
            "'Installer' boxes (command line: --installer-version, "
            "--installer-url, --installer-sha256) to offer one.")

    config_path = os.path.join(out_dir, "release_config.json")
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(release_config, f, indent=2)
    log("Wrote local release config: " + config_path)

    if not dry_run:
        with_r2_retries(lambda: s3.put_object(
            Bucket=patch_bucket,
            Key="release_config.json",
            Body=json.dumps(release_config, indent=2).encode("utf-8"),
            ContentType="application/json",
            CacheControl="no-cache, no-store, must-revalidate",
        ))
        state["stage"] = "config_live"
        log("Uploaded release_config.json to patch R2 bucket.")
    else:
        log("Dry run: release_config.json was NOT uploaded.")

    # ---- 8. Clean-up, last ---------------------------------------------
    # A failed clean-up never fails the release: everything players need is
    # already live. Old files left behind go on the next release.
    keep_keys = set()
    for entry in previous_files.values():
        digest = str(entry.get("sha256") or "")
        if _HEX64.match(digest):
            keep_keys.add(r2_key_for(digest))
    try:
        prune_orphaned_objects(s3, patch_bucket, manifest_files, dry_run, log,
                               keep_keys=keep_keys, confirm_cb=confirm_cb)
    except Exception as exc:
        log("WARNING: storage cleanup did not finish (%s). The release "
            "is not affected; old files are removed on the next release." % exc)

    elapsed = time.monotonic() - started
    log("")
    log("DRY RUN COMPLETE - nothing was published" if dry_run else "RELEASE COMPLETE")
    log("Files tracked: %d" % len(files))
    log("Paths excluded: %d (plus %d built-in name rules)"
        % (len(excluded_paths), len(ALWAYS_EXCLUDED_NAME_PATTERNS)))
    log("New patch-bucket objects: %d" % uploaded_count)
    log("New raw bytes represented: %s" % human_size(uploaded_bytes))
    log("Elapsed: %.1fs" % elapsed)
    return manifest, release_config
