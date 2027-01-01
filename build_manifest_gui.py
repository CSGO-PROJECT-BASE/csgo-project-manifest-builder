#!/usr/bin/env python3
"""
CS:GO Project - Release / Manifest Builder
==============================================
Developer-side GUI used to publish a new CS:GO Project release to
Cloudflare R2.

This file is the window only. The work is done by manifest_core.py, which
must sit beside it (build_manifest_cli.py uses the same file).

The tool:
  * scans a clean release directory (the exact directory that should exist
    on a player's PC);
  * SHA-256 hashes every release file;
  * stores each unique file once in R2 as gzip-compressed, content-addressed
    data under files/<hash[0:2]>/<hash[2:4]>/<hash>.gz;
  * writes and uploads manifest.json;
  * writes release_config.json containing ONLY public client settings;
  * remembers the GUI settings locally so you do not have to re-enter them.

EXCLUSIONS
----------
Which files are left OUT of the release is no longer decided in code. There
are no hardcoded exclusion lists any more. Instead, "Choose excluded
files..." opens a browser of the release folder where you tick exactly what
should not ship. Your choices are stored in the local settings file as
relative paths and re-applied on the next release, so this is a one-time
setup that you can revise whenever the build layout changes.

Ticking a folder excludes that folder and everything beneath it.

There is no full-install .7z any more (28 Dec 2026): CS:GO comes from the
player's Steam, and what is exactly Valve's is never uploaded. See
valve_stays_out.py.

The picker is the single source of truth. Saving it also rewrites
exclusions.json beside this tool; build_manifest_cli.py has no exclusion
rules of its own and reads that saved list, so a selection made here
overwrites what the command-line builder uses on its next run.

Since 7 October 2026 a short built-in list is left out of every release as
well, ticked or not: the launcher's run-time files, the log folders, and
junk by name (*.tmp, *.log, *.bak and the like, crash dumps, round backups,
screenshots). It is in manifest_core.py (ALWAYS_EXCLUDED_PATHS and
ALWAYS_EXCLUDED_NAME_PATTERNS).

There is a "Add recommended" button in the picker. It ticks the things that
have caused real breakage before (a WebView2 EBWebView profile shipped into
Program Files, the build machine's own csgo_gc inventory overwriting every
player's, build junk and per-machine state files). Nothing is excluded
unless you tick it, so an empty list ships literally everything in the
folder.

IMPORTANT:
  The R2 Access Key ID and Secret Access Key are developer credentials with
  write access. They are NEVER written into release_config.json and are
  NEVER bundled into the player installer.

The saved GUI settings are kept locally at:
  Windows: %APPDATA%\\CsgoProjectManifestBuilder\\settings.json
  Other OS: ~/.config/CsgoProjectManifestBuilder/settings.json

For best results, point "Release folder" at a clean staging directory that
contains the final player layout, not an already-installed player directory.
"""

import gzip
import hashlib
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import ClientError
except ImportError:
    boto3 = None
    Config = None
    ClientError = Exception


APP_NAME = "CSGO Project Manifest Builder"
BG = "#0b0e14"
PANEL = "#141924"
PANEL_BORDER = "#232a38"
INPUT_BG = "#0f131c"
ACCENT = "#4a7dff"
ACCENT_HOVER = "#6f9aff"
TEXT = "#f2f4f8"
MUTED = "#8a93a5"
GREEN = "#3ddc84"
RED = "#e0506a"
AMBER = "#e0b050"
FONT = "Segoe UI" if os.name == "nt" else "DejaVu Sans"

# 7 Oct 2026: everything that builds and publishes a release now lives in
# manifest_core.py, which build_manifest_cli.py imports too. This file is
# the window only. Before this each tool had its own copy of the same code
# and the copies had drifted apart.
from manifest_core import (
    ALWAYS_EXCLUDED_NAME_PATTERNS, ALWAYS_EXCLUDED_PATHS,
    CUSTOM_PATCH_BASE_URL, DEFAULT_GZIP_LEVEL,
    EXCLUSIONS_FILENAME, INSTALLER_CONFIG_KEYS,
    app_data_dir, build_release, collect_files, excluded_lookup,
    executable_dir, human_size, is_excluded, is_r2_dev_url, merge_exclusions,
    name_pattern_for, norm_rel, settings_path, should_include,
)

TICKED = "\u2611"      # ballot box with check
UNTICKED = "\u2610"    # empty ballot box
INHERITED = "\u2612"   # ballot box with X - excluded via an excluded parent

# ---------------------------------------------------------------------------
# Recommended exclusions
# ---------------------------------------------------------------------------
# NOT applied automatically. Nothing is excluded unless it is in the saved
# list, which is built by hand in the picker. These are what the "Add
# recommended" button offers, and they are here because each one has bitten
# a real release:
#
#   * EBWebView is Chromium's user-data directory, created by WebView2 on
#     whatever machine the launcher ran on. 422 files of cache, cookies, LOCK
#     files and a Local State naming the build machine. Shipped into
#     C:\Program Files (x86)\CSGO Project it gave every player a profile
#     whose ACL WebView2's sandboxed children cannot read, and the launcher
#     died on startup with "Microsoft Edge can't read and write to its data
#     directory".
#   * csgo_gc/inventory*.txt are written by the GC at runtime and edited in
#     place. The copy in a build folder is the developer's own play session
#     (inventory.txt was 156 KB of it). Shipping it hands every new player
#     someone else's data and wipes what existing players earned on every
#     patch. They must EXIST but must never be shipped with content - the
#     installer creates them empty when missing.
#   * The csgo_project_* / coordinator_runtime_last files are per-player
#     or per-machine launcher state picked up because the manifest was built
#     from a folder the launcher had been run in.
RECOMMENDED_DIR_NAMES = [
    "EBWebView", "webview2_data", "crashpad",
    "__pycache__", ".git", "build", "dist", "logs",
]
RECOMMENDED_FILE_NAMES = [
    ".DS_Store", "Thumbs.db", "desktop.ini",
    ".gitignore", ".gitattributes",
    ".cs_manifest.json", "manifest.json", "release_config.json",
    "csgo_project_state.tsv",
    "csgo_project_install_cache.txt",
    "csgo_project_remember.cfg",
    "coordinator_runtime_last.json",
]
RECOMMENDED_FILE_EXTENSIONS = [".pdb", ".tmp", ".log", ".pyc"]
RECOMMENDED_EXACT_PATHS = [
    "csgo_gc/inventory.txt",
    "csgo_gc/inventory_ack.txt",
    "csgo_gc/inventory_seq.txt",
]


DEFAULTS = {
    "version": "",
    "build_dir": "",
    "bucket": "",
    "endpoint": "",
    "patch_base_url": CUSTOM_PATCH_BASE_URL,
    "access_key": "",
    "secret_key": "",
    "workers": 8,
    # 7 Oct 2026: was 9. Level 9 takes noticeably longer than 6 for a file
    # that comes out about the same size.
    "gzip_level": DEFAULT_GZIP_LEVEL,
    # Typed in by hand when a new installer is put out; blank keeps what is
    # already published.
    "installer_version": "",
    "installer_url": "",
    "installer_sha256": "",
    # Relative paths (forward slashes) inside the release folder that must not
    # ship. Empty means everything ships. Edited via "Choose excluded files...".
    "excluded_paths": [],
}


# Reads the saved settings.
def load_settings() -> dict:
    data = dict(DEFAULTS)
    try:
        with open(settings_path(), "r", encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            data.update(saved)
            # 7 Oct 2026: the old default of 9 is sitting in everyone's saved
            # settings, so changing the default alone would change nothing.
            # A saved 9 is moved to 6 once; after that whatever is typed in
            # the box is kept, 9 included.
            if not saved.get("gzip_default_6_applied") and \
                    str(saved.get("gzip_level", "")).strip() == "9":
                data["gzip_level"] = DEFAULT_GZIP_LEVEL
    except (OSError, ValueError):
        pass
    if not isinstance(data.get("excluded_paths"), list):
        data["excluded_paths"] = []
    data["excluded_paths"] = sorted(
        {norm_rel(p) for p in data["excluded_paths"] if norm_rel(p)},
        key=str.lower,
    )
    return data


def save_settings(data: dict) -> None:
    path = settings_path()
    tmp = path + ".tmp"
    # Developer-only settings. The secret is local and never exported to R2.
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def write_exclusions_sidecar(excluded_paths) -> str:
    """Mirror the exclusion list to exclusions.json beside this tool.

    The picker is the single source of truth for what does not ship, and the
    command-line builder has no rules of its own any more - it reads what was
    saved here. Writing this file on every save means a selection made in the
    GUI immediately overwrites whatever the CLI would otherwise have used, so
    a one-time-use file you ticked cannot reach a live release through the
    other tool.
    """
    path = os.path.join(executable_dir(), EXCLUSIONS_FILENAME)
    payload = {
        "schema_version": 1,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "excluded_paths": sorted(
            {norm_rel(p) for p in (excluded_paths or []) if norm_rel(p)},
            key=str.lower,
        ),
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)
    return path


# ---------------------------------------------------------------------------
# Exclusion picker
# ---------------------------------------------------------------------------
def scan_recommended(build_dir: str) -> set:
    """Find the paths the 'Add recommended' button offers.

    This walks the real folder and returns real relative paths, so what gets
    saved is a location you can see in the tree rather than a pattern. An
    excluded folder is not descended into - there is no point enumerating
    422 files inside EBWebView when the folder itself is the answer.
    """
    found = set()
    dir_names = {d.lower() for d in RECOMMENDED_DIR_NAMES}
    file_names = {f.lower() for f in RECOMMENDED_FILE_NAMES}
    exts = {e.lower() for e in RECOMMENDED_FILE_EXTENSIONS}

    for root, dirs, files in os.walk(build_dir):
        rel_root = norm_rel(os.path.relpath(root, build_dir))
        if rel_root == ".":
            rel_root = ""
        keep = []
        for d in dirs:
            rel = (rel_root + "/" + d) if rel_root else d
            if d.lower() in dir_names:
                found.add(rel)
            else:
                keep.append(d)
        dirs[:] = keep
        for f in files:
            rel = (rel_root + "/" + f) if rel_root else f
            if f.lower() in file_names or os.path.splitext(f)[1].lower() in exts:
                found.add(rel)

    # Added whether or not they are in this particular build folder: they are
    # per-player files the installer creates empty, and if one shows up in a
    # future build it must already be on the list, not shipped once and then
    # noticed. See RECOMMENDED_EXACT_PATHS.
    found.update(RECOMMENDED_EXACT_PATHS)
    return found


class ExclusionPicker(tk.Toplevel):
    """Browse the release folder and tick what should not ship.

    Ticking a folder excludes the whole subtree; its children then show as
    excluded-via-parent and cannot be individually re-included, which keeps
    the saved list short and unambiguous (7-Zip gets the same list, and a
    "everything under X except Y" rule would not survive the round trip).
    """

    # The window where files are left out of a release.
    def __init__(self, parent, build_dir: str, excluded_paths):
        super().__init__(parent)
        self.title("Choose files to exclude from the release")
        self.configure(bg=BG)
        self.geometry("880x680")
        self.minsize(720, 520)
        self.transient(parent)
        self.build_dir = build_dir
        # lowercase -> original spelling, so matching is case-insensitive but
        # what we hand to 7-Zip keeps the on-disk case.
        self.excluded = {norm_rel(p).lower(): norm_rel(p)
                         for p in (excluded_paths or []) if norm_rel(p)}
        self.result = None
        self._loaded = set()

        self._build_ui()
        self._populate_root()
        self._refresh_list()

        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.on_cancel)

    # -- UI ---------------------------------------------------------------
    def _build_ui(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "CS.Treeview",
            background=INPUT_BG, fieldbackground=INPUT_BG, foreground=TEXT,
            bordercolor=PANEL_BORDER, rowheight=22,
        )
        style.configure(
            "CS.Treeview.Heading",
            background=PANEL, foreground=TEXT, relief="flat",
        )
        style.map("CS.Treeview", background=[("selected", ACCENT)],
                  foreground=[("selected", "#ffffff")])

        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=16, pady=(14, 6))
        tk.Label(head, text="Files to exclude", font=(FONT, 13, "bold"),
                 fg=TEXT, bg=BG).pack(anchor="w")
        tk.Label(
            head,
            text="Click the Excluded column (or select a row and press Space) "
                 "to toggle. Ticking a folder excludes everything inside it. "
                 "This list is what the release leaves out. "
                 "Junk such as logs, .tmp and .bak files, crash dumps and "
                 "screenshots is always left out as well, ticked or not.",
            font=(FONT, 9), fg=MUTED, bg=BG, wraplength=820, justify="left",
        ).pack(anchor="w", pady=(3, 0))

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=6)

        tree_frame = tk.Frame(body, bg=INPUT_BG, highlightbackground=PANEL_BORDER,
                              highlightthickness=1)
        tree_frame.pack(side="left", fill="both", expand=True)

        self.tree = ttk.Treeview(
            tree_frame, style="CS.Treeview", columns=("state",),
            selectmode="extended",
        )
        self.tree.heading("#0", text="Release folder", anchor="w")
        self.tree.heading("state", text="Excluded", anchor="center")
        self.tree.column("#0", width=520, stretch=True)
        self.tree.column("state", width=130, anchor="center", stretch=False)

        vbar = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vbar.set)
        vbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)

        self.tree.tag_configure("excluded", foreground=RED)
        self.tree.tag_configure("inherited", foreground=MUTED)
        self.tree.tag_configure("included", foreground=TEXT)

        self.tree.bind("<<TreeviewOpen>>", self.on_open)
        self.tree.bind("<Button-1>", self.on_click)
        self.tree.bind("<space>", self.on_space)

        side = tk.Frame(body, bg=BG, width=250)
        side.pack(side="left", fill="y", padx=(12, 0))
        side.pack_propagate(False)

        self.count_var = tk.StringVar(value="Excluded: 0")
        tk.Label(side, textvariable=self.count_var, font=(FONT, 10, "bold"),
                 fg=TEXT, bg=BG, anchor="w").pack(fill="x")
        tk.Label(side, text="Everything on this list is left out of the "
                            "release.", font=(FONT, 8), fg=MUTED, bg=BG,
                 wraplength=240, justify="left", anchor="w").pack(fill="x", pady=(2, 6))

        list_frame = tk.Frame(side, bg=INPUT_BG, highlightbackground=PANEL_BORDER,
                              highlightthickness=1)
        list_frame.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(
            list_frame, bg=INPUT_BG, fg=TEXT, selectbackground=ACCENT,
            selectforeground="#ffffff", relief="flat", font=("Consolas", 8),
            activestyle="none", selectmode="extended",
        )
        lbar = ttk.Scrollbar(list_frame, orient="vertical",
                             command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=lbar.set)
        lbar.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="both", expand=True, padx=4, pady=4)

        self._side_button(side, "Remove selected", self.remove_selected)
        self._side_button(side, "Add recommended", self.add_recommended)
        self._side_button(side, "Clear all", self.clear_all)

        self.status_var = tk.StringVar(value="")
        tk.Label(self, textvariable=self.status_var, font=(FONT, 9),
                 fg=AMBER, bg=BG, anchor="w").pack(fill="x", padx=16)

        footer = tk.Frame(self, bg=BG)
        footer.pack(fill="x", padx=16, pady=(6, 14))
        tk.Button(
            footer, text="Save exclusions", command=self.on_save,
            bg=ACCENT, fg="#ffffff", activebackground=ACCENT_HOVER,
            activeforeground="#ffffff", relief="flat",
            font=(FONT, 10, "bold"), padx=18, pady=9, cursor="hand2",
        ).pack(side="right")
        tk.Button(
            footer, text="Cancel", command=self.on_cancel,
            bg=PANEL_BORDER, fg=TEXT, activebackground=ACCENT,
            activeforeground="#ffffff", relief="flat",
            font=(FONT, 9), padx=14, pady=9, cursor="hand2",
        ).pack(side="right", padx=(0, 8))

    def _side_button(self, parent, text, command):
        tk.Button(
            parent, text=text, command=command, bg=PANEL_BORDER, fg=TEXT,
            activebackground=ACCENT, activeforeground="#ffffff", relief="flat",
            font=(FONT, 9), padx=10, pady=7, cursor="hand2",
        ).pack(fill="x", pady=(6, 0))

    # -- tree population --------------------------------------------------
    def _populate_root(self):
        for item in self.tree.get_children(""):
            self.tree.delete(item)
        self._loaded.clear()
        if not os.path.isdir(self.build_dir):
            self.status_var.set("Release folder does not exist: %s" % self.build_dir)
            return
        self._fill("", self.build_dir)

    def _fill(self, parent_iid, dir_path):
        """Insert one directory's children. Folders get a placeholder child so
        they show an expand arrow; the real contents load on first open, which
        keeps a folder with tens of thousands of files responsive."""
        try:
            entries = sorted(
                os.scandir(dir_path),
                key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
            )
        except OSError as exc:
            self.status_var.set("Could not read %s (%s)" % (dir_path, exc))
            return

        for entry in entries:
            rel = (parent_iid + "/" + entry.name) if parent_iid else entry.name
            is_dir = entry.is_dir(follow_symlinks=False)
            self.tree.insert(
                parent_iid, "end", iid=rel,
                text=("\U0001F4C1 " if is_dir else "     ") + entry.name,
                values=("",),
            )
            if is_dir:
                self.tree.insert(rel, "end", iid=rel + "\x00placeholder",
                                 text="loading...", values=("",))
            self._set_state(rel)
        self._loaded.add(parent_iid)

    def on_open(self, _event=None):
        iid = self.tree.focus()
        if not iid or iid in self._loaded:
            return
        placeholder = iid + "\x00placeholder"
        if self.tree.exists(placeholder):
            self.tree.delete(placeholder)
        self._fill(iid, os.path.join(self.build_dir, iid.replace("/", os.sep)))

    # -- state ------------------------------------------------------------
    def _lookup(self):
        return set(self.excluded.keys())

    def _set_state(self, iid):
        if not self.tree.exists(iid) or "\x00" in iid:
            return
        low = iid.lower()
        if low in self.excluded:
            self.tree.item(iid, values=(TICKED + " excluded",), tags=("excluded",))
        elif is_excluded(iid, self._lookup()):
            self.tree.item(iid, values=(INHERITED + " via parent",),
                           tags=("inherited",))
        elif name_pattern_for(iid) or is_excluded(
                iid, excluded_lookup(ALWAYS_EXCLUDED_PATHS)):
            # 7 Oct 2026: shown so it is plain these never ship, ticked or not.
            self.tree.item(iid, values=(INHERITED + " always left out",),
                           tags=("inherited",))
        else:
            self.tree.item(iid, values=(UNTICKED,), tags=("included",))

    def _refresh_states(self, parent=""):
        for iid in self.tree.get_children(parent):
            if "\x00" in iid:
                continue
            self._set_state(iid)
            self._refresh_states(iid)

    def _refresh_list(self):
        self.listbox.delete(0, "end")
        for path in sorted(self.excluded.values(), key=str.lower):
            on_disk = os.path.exists(os.path.join(self.build_dir,
                                                  path.replace("/", os.sep)))
            self.listbox.insert("end", path if on_disk
                                else path + "   (not in this build)")
        self.count_var.set("Excluded: %d" % len(self.excluded))

    # Leaves a file or folder out, or takes it in again.
    def _toggle(self, iid):
        if not iid or "\x00" in iid:
            return
        low = iid.lower()
        if low in self.excluded:
            del self.excluded[low]
        elif is_excluded(iid, self._lookup()):
            # Excluded because a parent folder is. Un-ticking here would be a
            # lie - the whole subtree is gone from the archive too - so say so
            # rather than silently doing nothing.
            self.status_var.set(
                "'%s' is excluded because a parent folder is ticked. "
                "Un-tick the parent to include it." % iid
            )
            return
        else:
            self.excluded[low] = iid
        self.status_var.set("")
        self._refresh_states()
        self._refresh_list()

    def on_click(self, event):
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        if self.tree.identify_column(event.x) != "#1":
            return
        iid = self.tree.identify_row(event.y)
        if iid:
            self._toggle(iid)
            return "break"

    def on_space(self, _event=None):
        for iid in self.tree.selection():
            self._toggle(iid)
        return "break"

    # -- side buttons -----------------------------------------------------
    def remove_selected(self):
        indices = list(self.listbox.curselection())
        if not indices:
            self.status_var.set("Select one or more entries in the list first.")
            return
        paths = sorted(self.excluded.values(), key=str.lower)
        for i in indices:
            self.excluded.pop(paths[i].lower(), None)
        self.status_var.set("")
        self._refresh_states()
        self._refresh_list()

    def clear_all(self):
        if not self.excluded:
            return
        if not messagebox.askyesno(
            APP_NAME,
            "Clear all %d exclusions?\n\nEvery file in the release folder "
            "would then be manifested and shipped." % len(self.excluded),
            parent=self, default="no", icon="warning",
        ):
            return
        self.excluded.clear()
        self._refresh_states()
        self._refresh_list()

    # Leaves out what usually does not belong in a release.
    def add_recommended(self):
        if not os.path.isdir(self.build_dir):
            self.status_var.set("Pick a valid release folder first.")
            return
        self.status_var.set("Scanning for recommended exclusions...")
        self.update_idletasks()

        def done(found):
            added = 0
            for path in sorted(found, key=str.lower):
                low = path.lower()
                if low not in self.excluded and not is_excluded(path, self._lookup()):
                    self.excluded[low] = path
                    added += 1
            self._refresh_states()
            self._refresh_list()
            self.status_var.set(
                "Added %d recommended exclusion(s)." % added if added
                else "Nothing to add - the recommended entries are already excluded."
            )

        def work():
            try:
                found = scan_recommended(self.build_dir)
            except Exception as exc:
                # The text is worked out now: Python forgets "exc" once this
                # except block ends, before the window gets to show it.
                self.after(0, lambda msg="Scan failed: %s" % exc: self.status_var.set(msg))
                return
            self.after(0, lambda: done(found))

        threading.Thread(target=work, daemon=True).start()

    # -- close ------------------------------------------------------------
    def on_save(self):
        self.result = sorted(self.excluded.values(), key=str.lower)
        self.grab_release()
        self.destroy()

    def on_cancel(self):
        self.result = None
        self.grab_release()
        self.destroy()


# The window of the manifest builder.
class BuilderApp(tk.Tk):
    # Makes the window.
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.configure(bg=BG)
        self.geometry("920x940")
        self.minsize(860, 780)
        self.resizable(True, True)

        self.settings = load_settings()

        # Migrate settings from the previous single-bucket GUI.
        legacy_bucket = self.settings.get("bucket", "")
        if not self.settings.get("patch_bucket"):
            self.settings["patch_bucket"] = legacy_bucket

        self.running = False

        # The exclusion list lives here rather than in a tk variable: it is a
        # list of paths, edited in its own window, and saved with the rest of
        # the settings.
        self.excluded_paths = list(self.settings.get("excluded_paths", []))

        self.version_var = tk.StringVar(value=self.settings["version"])
        self.build_dir_var = tk.StringVar(value=self.settings["build_dir"])
        self.patch_bucket_var = tk.StringVar(value=self.settings.get("patch_bucket", ""))
        self.endpoint_var = tk.StringVar(value=self.settings["endpoint"])
        self.patch_url_var = tk.StringVar(value=self.settings["patch_base_url"])
        self.access_var = tk.StringVar(value=self.settings["access_key"])
        self.secret_var = tk.StringVar(value=self.settings["secret_key"])
        self.workers_var = tk.StringVar(value=str(self.settings["workers"]))
        self.gzip_var = tk.StringVar(
            value=str(self.settings.get("gzip_level", DEFAULT_GZIP_LEVEL)))
        self.recheck_var = tk.BooleanVar(value=False)
        self.installer_version_var = tk.StringVar(
            value=str(self.settings.get("installer_version", "") or ""))
        self.installer_url_var = tk.StringVar(
            value=str(self.settings.get("installer_url", "") or ""))
        self.installer_sha_var = tk.StringVar(
            value=str(self.settings.get("installer_sha256", "") or ""))
        # Set when the window is closed part-way through a release: the
        # release stops at the next safe point and then the window closes.
        self.cancel_requested = False
        self.close_when_done = False
        self.last_run_was_dry = False
        self.dry_var = tk.BooleanVar(value=False)
        self.show_secret_var = tk.BooleanVar(value=False)
        self.exclusion_summary_var = tk.StringVar(value="")

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.build_styles()
        self.build_ui()
        self.update_exclusion_summary()

    def build_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "CS.Horizontal.TProgressbar",
            troughcolor=INPUT_BG,
            bordercolor=PANEL_BORDER,
            background=ACCENT,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
            thickness=10,
        )

    def card(self, parent, title):
        frame = tk.Frame(
            parent, bg=PANEL, highlightbackground=PANEL_BORDER,
            highlightthickness=1
        )
        frame.pack(fill="x", padx=18, pady=7)
        tk.Label(
            frame, text=title, font=(FONT, 11, "bold"),
            fg=TEXT, bg=PANEL, anchor="w"
        ).pack(fill="x", padx=16, pady=(13, 6))
        return frame

    # One box to type in.
    def field(self, parent, label, variable, show=None, browse=False):
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", padx=16, pady=5)
        tk.Label(
            row, text=label, width=25, anchor="w",
            font=(FONT, 9), fg=MUTED, bg=PANEL
        ).pack(side="left")
        entry = tk.Entry(
            row, textvariable=variable, font=(FONT, 10),
            bg=INPUT_BG, fg=TEXT, insertbackground=TEXT,
            relief="flat", highlightthickness=1,
            highlightbackground=PANEL_BORDER,
            highlightcolor=ACCENT,
            show=show or "",
        )
        entry.pack(side="left", fill="x", expand=True, ipady=6)
        if browse:
            tk.Button(
                row, text="Browse", command=self.browse_build,
                bg=PANEL_BORDER, fg=TEXT, activebackground=ACCENT,
                activeforeground="#ffffff", relief="flat",
                font=(FONT, 9), padx=12, pady=6, cursor="hand2"
            ).pack(side="left", padx=(8, 0))
        return entry

    def _make_scrollable(self, parent) -> tk.Frame:
        """Wrap all UI content in a vertically scrollable canvas so nothing
        at the bottom of the window is ever unreachable, regardless of how
        small the window is resized or how much content is on screen."""
        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill="both", expand=True)

        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0)
        vbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vbar.set)
        vbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        content = tk.Frame(canvas, bg=BG)
        window_id = canvas.create_window((0, 0), window=content, anchor="nw")

        def on_content_configure(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))
        content.bind("<Configure>", on_content_configure)

        def on_canvas_configure(event):
            canvas.itemconfig(window_id, width=event.width)
        canvas.bind("<Configure>", on_canvas_configure)

        def on_mousewheel(event):
            if event.num == 4:
                canvas.yview_scroll(-3, "units")
            elif event.num == 5:
                canvas.yview_scroll(3, "units")
            else:
                canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        def bind_mousewheel(_event=None):
            canvas.bind_all("<MouseWheel>", on_mousewheel)
            canvas.bind_all("<Button-4>", on_mousewheel)
            canvas.bind_all("<Button-5>", on_mousewheel)

        def unbind_mousewheel(_event=None):
            canvas.unbind_all("<MouseWheel>")
            canvas.unbind_all("<Button-4>")
            canvas.unbind_all("<Button-5>")

        canvas.bind("<Enter>", bind_mousewheel)
        canvas.bind("<Leave>", unbind_mousewheel)

        return content

    # Puts everything in the window.
    def build_ui(self):
        content = self._make_scrollable(self)

        header = tk.Frame(content, bg=BG)
        header.pack(fill="x", padx=28, pady=(22, 8))
        tk.Label(
            header, text="CS:GO PROJECT",
            font=(FONT, 16, "bold"), fg=TEXT, bg=BG
        ).pack(anchor="w")
        tk.Label(
            header, text="Release / Manifest Builder",
            font=(FONT, 10), fg=MUTED, bg=BG
        ).pack(anchor="w", pady=(2, 0))
        self.top_publish_btn = tk.Button(
            header, text="BUILD & PUBLISH RELEASE", command=self.start_build,
            bg=ACCENT, fg="#ffffff", activebackground=ACCENT_HOVER,
            activeforeground="#ffffff", relief="flat",
            font=(FONT, 10, "bold"), padx=18, pady=10, cursor="hand2"
        )
        self.top_publish_btn.place(relx=1.0, rely=0.5, anchor="e")

        release = self.card(content, "Release")
        self.field(release, "Version number", self.version_var)
        self.field(release, "Release folder", self.build_dir_var, browse=True)

        # ---- Exclusions -------------------------------------------------
        exclusions = self.card(content, "Files to exclude")
        row = tk.Frame(exclusions, bg=PANEL)
        row.pack(fill="x", padx=16, pady=(0, 4))
        tk.Button(
            row, text="Choose excluded files...", command=self.open_exclusions,
            bg=ACCENT, fg="#ffffff", activebackground=ACCENT_HOVER,
            activeforeground="#ffffff", relief="flat",
            font=(FONT, 9, "bold"), padx=14, pady=8, cursor="hand2"
        ).pack(side="left")
        self.exclusion_label = tk.Label(
            row, textvariable=self.exclusion_summary_var, font=(FONT, 9),
            fg=MUTED, bg=PANEL, anchor="w", justify="left", wraplength=620
        )
        self.exclusion_label.pack(side="left", fill="x", expand=True, padx=(12, 0))
        tk.Label(
            exclusions,
            text="Tick here what must not ship. The same list is applied "
                 "to every release. Your choices are "
                 "saved and reused on the next release. On top of your list, "
                 "these are always left out: " + ", ".join(
                     ALWAYS_EXCLUDED_PATHS + ALWAYS_EXCLUDED_NAME_PATTERNS) + ".",
            font=(FONT, 8), fg=MUTED, bg=PANEL, anchor="w",
            wraplength=800, justify="left"
        ).pack(fill="x", padx=16, pady=(2, 12))

        cloud = self.card(content, "Cloudflare R2")
        self.field(cloud, "Patch R2 bucket name", self.patch_bucket_var)
        self.field(cloud, "S3 API endpoint", self.endpoint_var, show=None)
        self.field(cloud, "Patch public URL", self.patch_url_var)
        self.field(cloud, "Access Key ID", self.access_var)
        self.secret_entry = self.field(
            cloud, "Secret Access Key", self.secret_var, show="*"
        )
        tk.Checkbutton(
            cloud, text="Show secret key", variable=self.show_secret_var,
            command=self.toggle_secret, bg=PANEL, fg=MUTED,
            selectcolor=INPUT_BG, activebackground=PANEL,
            activeforeground=TEXT
        ).pack(anchor="w", padx=16, pady=(0, 5))

        advanced = self.card(content, "Upload options")
        self.field(advanced, "Parallel workers", self.workers_var)
        self.field(advanced, "Gzip compression level", self.gzip_var)
        tk.Checkbutton(
            advanced,
            text="Re-check every file this time (slower: reads the whole "
                 "game again instead of skipping files that have not changed)",
            variable=self.recheck_var, bg=PANEL, fg=MUTED,
            selectcolor=INPUT_BG, activebackground=PANEL,
            activeforeground=TEXT, wraplength=760, justify="left"
        ).pack(anchor="w", padx=16, pady=(3, 3))
        tk.Checkbutton(
            advanced, text="Dry run (hash/build locally, do not upload)",
            variable=self.dry_var, bg=PANEL, fg=MUTED,
            selectcolor=INPUT_BG, activebackground=PANEL,
            activeforeground=TEXT
        ).pack(anchor="w", padx=16, pady=(3, 10))

        # 7 Oct 2026: these three used to be added to release_config.json by
        # hand and uploaded by hand, and they are missing from what is
        # published today. Typed here once, they go into every release from
        # then on.
        installer = self.card(content, "Installer offered to players")
        self.field(installer, "Installer version", self.installer_version_var)
        self.field(installer, "Installer download address", self.installer_url_var)
        self.field(installer, "Installer checksum (SHA-256)", self.installer_sha_var)
        tk.Label(
            installer,
            text="Fill these in when you put out a new installer: the version "
                 "(for example 0.0.1), the https address of "
                 "CsgoProjectInstaller.exe, and the checksum that BUILD "
                 "INSTALLER.bat shows and copies. All three or none. Left "
                 "blank, whatever is already published is kept.",
            font=(FONT, 8), fg=MUTED, bg=PANEL, anchor="w",
            wraplength=760, justify="left"
        ).pack(fill="x", padx=16, pady=(0, 8))

        bottom = tk.Frame(content, bg=BG)
        bottom.pack(fill="both", expand=True, padx=28, pady=(5, 18))

        self.progress = ttk.Progressbar(
            bottom, style="CS.Horizontal.TProgressbar",
            mode="determinate", maximum=100
        )
        self.progress.pack(fill="x", pady=(0, 4))
        self.archive_status_var = tk.StringVar(value="Ready.")
        tk.Label(
            bottom, textvariable=self.archive_status_var, font=(FONT, 9),
            fg=MUTED, bg=BG, anchor="w"
        ).pack(fill="x", pady=(0, 3))
        self.status_var = tk.StringVar(value="Ready.")
        tk.Label(
            bottom, textvariable=self.status_var, font=(FONT, 9),
            fg=MUTED, bg=BG, anchor="w"
        ).pack(fill="x")

        log_frame = tk.Frame(
            bottom, bg=INPUT_BG, highlightbackground=PANEL_BORDER,
            highlightthickness=1
        )
        log_frame.pack(fill="both", expand=True, pady=(8, 10))
        self.log_text = tk.Text(
            log_frame, bg=INPUT_BG, fg=TEXT, insertbackground=TEXT,
            relief="flat", font=("Consolas", 9), wrap="word"
        )
        self.log_text.pack(fill="both", expand=True, padx=8, pady=8)
        self.log_text.configure(state="disabled")

        buttons = tk.Frame(bottom, bg=BG)
        buttons.pack(fill="x")
        self.publish_btn = tk.Button(
            buttons, text="Build & Publish Release",
            command=self.start_build, bg=ACCENT, fg="#ffffff",
            activebackground=ACCENT_HOVER, activeforeground="#ffffff",
            relief="flat", font=(FONT, 10, "bold"),
            padx=18, pady=10, cursor="hand2"
        )
        self.publish_btn.pack(side="right")
        tk.Button(
            buttons, text="Save Settings",
            command=self.save_from_ui, bg=PANEL_BORDER, fg=TEXT,
            activebackground=ACCENT, activeforeground="#ffffff",
            relief="flat", font=(FONT, 9),
            padx=14, pady=10, cursor="hand2"
        ).pack(side="right", padx=(0, 8))

        tk.Label(
            bottom,
            text="Developer tool: R2 write credentials are saved locally and are never exported to players.",
            font=(FONT, 8), fg=MUTED, bg=BG, anchor="w"
        ).pack(fill="x", pady=(8, 0))

    # -- exclusions -------------------------------------------------------
    def update_exclusion_summary(self):
        count = len(self.excluded_paths)
        if not count:
            self.exclusion_summary_var.set(
                "Nothing excluded — every file in the release folder will "
                "be shipped."
            )
            self.exclusion_label.configure(fg=AMBER)
            return
        preview = ", ".join(self.excluded_paths[:4])
        if count > 4:
            preview += ", +%d more" % (count - 4)
        self.exclusion_summary_var.set(
            "%d path%s excluded: %s" % (count, "" if count == 1 else "s", preview)
        )
        self.exclusion_label.configure(fg=MUTED)

    # Opens the window where files are left out.
    def open_exclusions(self):
        build_dir = self.build_dir_var.get().strip()
        if not build_dir or not os.path.isdir(build_dir):
            messagebox.showerror(
                APP_NAME,
                "Pick a valid release folder first — the picker browses "
                "that folder."
            )
            return
        picker = ExclusionPicker(self, build_dir, self.excluded_paths)
        self.wait_window(picker)
        if picker.result is None:
            return
        self.excluded_paths = picker.result
        self.update_exclusion_summary()
        self.save_from_ui()
        self.status_var.set(
            "Exclusion list saved (%d path(s))." % len(self.excluded_paths)
        )

    def toggle_secret(self):
        self.secret_entry.configure(
            show="" if self.show_secret_var.get() else "*"
        )

    def browse_build(self):
        path = filedialog.askdirectory(title="Select clean CS:GO Project release folder")
        if path:
            previous = self.build_dir_var.get().strip()
            self.build_dir_var.set(path)
            # Exclusions are relative paths into a specific folder layout.
            # Pointing at a different folder does not invalidate them (the
            # layout is usually the same), but it is worth saying so rather
            # than silently applying a list built somewhere else.
            if previous and os.path.normpath(previous) != os.path.normpath(path) \
                    and self.excluded_paths:
                self.status_var.set(
                    "Release folder changed — the saved exclusion list "
                    "(%d path(s)) still applies. Re-check it in 'Choose "
                    "excluded files...'." % len(self.excluded_paths)
                )
            self.save_from_ui()

    # Saves what was typed.
    def save_from_ui(self):
        data = {
            "version": self.version_var.get().strip(),
            "build_dir": self.build_dir_var.get().strip(),
            "patch_bucket": self.patch_bucket_var.get().strip(),
            "endpoint": self.endpoint_var.get().strip(),
            "patch_base_url": self.patch_url_var.get().strip(),
            "access_key": self.access_var.get().strip(),
            "secret_key": self.secret_var.get(),
            "workers": self.workers_var.get().strip(),
            "gzip_level": self.gzip_var.get().strip(),
            "gzip_default_6_applied": True,
            "installer_version": self.installer_version_var.get().strip(),
            "installer_url": self.installer_url_var.get().strip(),
            "installer_sha256": self.installer_sha_var.get().strip(),
            "excluded_paths": list(self.excluded_paths),
        }
        # What an older builder on this PC still needs (the old full download's
        # boxes) stays in the settings file as it was.
        save_settings({**{k: v for k, v in self.settings.items() if k not in data}, **data})
        # Keep the portable copy in step, so the command-line builder always
        # sees the selection you just made rather than an older one.
        try:
            write_exclusions_sidecar(self.excluded_paths)
        except OSError as exc:
            self.status_var.set(
                "Settings saved, but %s could not be written (%s)."
                % (EXCLUSIONS_FILENAME, exc)
            )
            return
        self.status_var.set("Settings saved.")

    def append_log(self, text):
        def do():
            self.log_text.configure(state="normal")
            self.log_text.insert("end", text + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        self.after(0, do)

    def ask_from_worker(self, key, message):
        """A yes/no question from the release thread, shown by the window
        thread. Waits for the answer. 7 Oct 2026."""
        answered = threading.Event()
        answer = {"yes": False}

        def do():
            try:
                answer["yes"] = bool(messagebox.askyesno(
                    APP_NAME, message, default="no", icon="warning"))
            finally:
                answered.set()

        self.after(0, do)
        answered.wait()
        return answer["yes"]

    # Checks everything and starts the build.
    def start_build(self):
        if self.running:
            return

        try:
            workers = int(self.workers_var.get())
            gzip_level = int(self.gzip_var.get())
        except ValueError:
            messagebox.showerror(
                APP_NAME, "Parallel workers and gzip level must be numbers."
            )
            return

        # Nothing is excluded by default any more, so an empty list is a
        # legitimate choice - but it is also what you get if you have never
        # opened the picker, and shipping a folder the launcher has run in is
        # how a developer's WebView2 profile and csgo_gc inventory reached
        # players. Confirm once rather than assume.
        if not self.excluded_paths:
            if not messagebox.askyesno(
                APP_NAME,
                "No files are excluded from this release.\n\n"
                "Every file in the release folder will be hashed, "
                "manifested, shipped, and pushed to existing installs on "
                "update. If the launcher has ever been run in this folder "
                "that includes its WebView2 profile (EBWebView) and this "
                "machine's own csgo_gc inventory.\n\n"
                "Open 'Choose excluded files...' and use 'Add recommended' "
                "if that is not what you want.\n\n"
                "Publish with nothing excluded?",
                default="no", icon="warning",
            ):
                self.status_var.set(
                    "Publish cancelled - set up the exclusion list first."
                )
                return

        # Guard against publishing a development-only r2.dev URL into
        # release_config.json - the cause of the 2026-08-28 expired-cert
        # outage. r2.dev is Cloudflare's dev endpoint (rate-limited,
        # unsupported for production, no certificate guarantees), so require a
        # deliberate override rather than letting it be the silent default.
        r2dev_fields = [
            name for name, val in (
                ("Patch public URL", self.patch_url_var.get()),
            ) if is_r2_dev_url(val)
        ]
        if r2dev_fields:
            proceed = messagebox.askyesno(
                APP_NAME,
                "%s is set to a Cloudflare r2.dev address.\n\n"
                "r2.dev is Cloudflare's development-only endpoint: it is "
                "rate-limited and unsupported for production, and an expired "
                "r2.dev certificate has already broken live installs "
                "(SSL: certificate has expired).\n\n"
                "Use a custom domain mapped to the bucket instead, e.g.:\n"
                "    %s\n\n"
                "Publish with the r2.dev address anyway?"
                % (" and ".join(r2dev_fields),
                   CUSTOM_PATCH_BASE_URL),
                default="no",
                icon="warning",
            )
            if not proceed:
                self.status_var.set(
                    "Publish cancelled - point the public URL(s) at a custom domain."
                )
                return

        self.save_from_ui()
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self.progress["value"] = 0
        self.status_var.set("Starting...")
        self.archive_status_var.set("Preparing...")
        self.running = True
        self.cancel_requested = False
        self.close_when_done = False
        self.last_run_was_dry = bool(self.dry_var.get())
        self.publish_btn.configure(state="disabled", bg=PANEL_BORDER, fg=MUTED)
        self.top_publish_btn.configure(state="disabled", bg=PANEL_BORDER, fg=MUTED)

        args = dict(
            build_dir=self.build_dir_var.get().strip(),
            version=self.version_var.get().strip(),
            patch_bucket=self.patch_bucket_var.get().strip(),
            endpoint=self.endpoint_var.get().strip(),
            patch_base_url=self.patch_url_var.get().strip(),
            access_key=self.access_var.get().strip(),
            secret_key=self.secret_var.get(),
            workers=workers,
            gzip_level=gzip_level,
            excluded_paths=list(self.excluded_paths),
            dry_run=self.dry_var.get(),
            recheck_all=bool(self.recheck_var.get()),
            config_overrides={
                "installer_version": self.installer_version_var.get().strip(),
                "installer_url": self.installer_url_var.get().strip(),
                "installer_sha256": self.installer_sha_var.get().strip(),
            },
        )
        threading.Thread(target=self.worker, kwargs=args, daemon=True).start()

    # Does the build on a thread of its own, so the window keeps working.
    def worker(self, **args):
        try:
            self.append_log("Starting release build...")
            self.append_log("R2 token must have Object Read + Write on the bucket.")
            manifest, config = build_release(
                **args,
                log_cb=self.append_log,
                progress_cb=self.update_progress,
                confirm_cb=self.ask_from_worker,
                cancel_cb=lambda: self.cancel_requested,
            )
            self.after(
                0,
                lambda: self.finish_success(manifest, config)
            )
        except Exception as exc:
            self.append_log("ERROR: " + str(exc))
            self.after(
                0,
                lambda msg=str(exc): self.finish_error(msg)
            )

    def update_progress(self, done, total, label="Processing release files"):
        # 7 Oct 2026: one screen update for every file is a lot when most
        # files now take no time at all, so only some of them are shown.
        if not (done <= 5 or done % 20 == 0 or done >= total):
            return
        pct = (done / total * 100) if total else 0

        def do():
            self.progress.configure(value=pct)
            self.status_var.set("%s: %d / %d" % (label, done, total))
        self.after(0, do)

    # Says that it is done, or that it was only a dry run.
    def finish_success(self, manifest, config):
        self.running = False
        self.publish_btn.configure(state="normal", bg=ACCENT, fg="#ffffff")
        self.top_publish_btn.configure(state="normal", bg=ACCENT, fg="#ffffff")
        self.progress["value"] = 100
        # 7 Oct 2026: a dry run used to end with "published successfully".
        if self.last_run_was_dry:
            self.status_var.set(
                "Dry run of %s finished. Nothing was published."
                % manifest.get("version")
            )
            self.archive_status_var.set("Dry run complete")
            messagebox.showinfo(
                APP_NAME,
                "Dry run of %s finished. NOTHING was published.\n\n"
                "%d files would be listed, %d path(s) excluded.\n\n"
                "The manifest.json and release_config.json it would publish "
                "were written beside this tool so you can look at them."
                % (manifest.get("version"), manifest.get("file_count", 0),
                   len(manifest.get("excluded_paths", [])))
            )
        else:
            self.status_var.set(
                "Release %s published successfully." % manifest.get("version")
            )
            self.archive_status_var.set("Complete")
            messagebox.showinfo(
                APP_NAME,
                "Release %s is published.\n\n"
                "%d files manifested, %d path(s) excluded.\n\n"
                "manifest.json and release_config.json were written beside this tool."
                % (manifest.get("version"), manifest.get("file_count", 0),
                   len(manifest.get("excluded_paths", [])))
            )
        if self.close_when_done:
            self.destroy()

    def finish_error(self, msg):
        self.running = False
        self.publish_btn.configure(state="normal", bg=ACCENT, fg="#ffffff")
        self.top_publish_btn.configure(state="normal", bg=ACCENT, fg="#ffffff")
        # The message ends with "WHERE THE RELEASE STANDS", written by
        # manifest_core.py, so it is always clear what players can see.
        if self.cancel_requested:
            self.status_var.set("Release stopped.")
            messagebox.showwarning(APP_NAME, "The release was stopped.\n\n" + msg)
        else:
            self.status_var.set("Build failed.")
            messagebox.showerror(APP_NAME, "Release build failed:\n\n" + msg)
        if self.close_when_done:
            self.destroy()

    # Closing during a build asks first.
    def on_close(self):
        try:
            self.save_from_ui()
        except Exception:
            pass
        # 7 Oct 2026: closing part-way through used to kill the upload
        # wherever it happened to be, with nothing said about what players
        # were left with. Now the release is asked to stop at the next safe
        # point (the file being uploaded is finished or dropped whole), a box says where
        # the release stands, and then the window closes.
        if self.running:
            if self.cancel_requested:
                if messagebox.askyesno(
                    APP_NAME,
                    "Still finishing the step it was on.\n\n"
                    "Close right now anyway? You will not be told where the "
                    "release stands.",
                    default="no", icon="warning",
                ):
                    self.destroy()
                return
            if not messagebox.askyesno(
                APP_NAME,
                "A release is still running.\n\n"
                "Stop it? It stops at the next safe point, tells you what "
                "players can and cannot see, and then this window closes. "
                "Files already uploaded are kept and reused next time.",
                default="no", icon="warning",
            ):
                return
            self.cancel_requested = True
            self.close_when_done = True
            self.status_var.set("Stopping at the next safe point...")
            return
        self.destroy()


def main():
    app = BuilderApp()
    app.mainloop()


if __name__ == "__main__":
    main()
