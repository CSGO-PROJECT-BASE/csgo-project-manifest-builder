# CS:GO Project: how to publish a release

This guide is for the Manifest Builder, the program you run on your own PC to
put a new version of the game out to players.

## The files in this folder

- `build_manifest_gui.py` is the window.
- `build_manifest_cli.py` is the same thing without a window, run from a command prompt.
- `manifest_core.py` does the actual work. Both of the files above use it, so it
  must always sit beside them.
- `build_manifest_builder.bat` turns the window into `dist\CsgoProjectManifestBuilder.exe`.
- `valve_stays_out.py`, `csgo_base.py`, `csgo_pieces.py` and `csgo_earlier.py`, with the
  lists `csgo_files.json`, `csgo_pieces.json.gz`, `csgo_left_out.json.gz` and
  `csgo_earlier.json.gz`, keep
  Valve's own files out of our storage (see below).

After changing any `.py` file you must run `build_manifest_builder.bat` again,
or the exe carries on using the old code.

Rebuilding the exe empties the `dist` folder first. Anything you want to keep
from there (the last `manifest.json` and `release_config.json`) must be copied somewhere else before you rebuild.
Your settings and your list of excluded files are safe: they are kept in
`%APPDATA%\CsgoProjectManifestBuilder`, not in `dist`.

## The release folder

Keep the launcher and the game in one folder, laid out exactly as it should be
on a player's PC:

```text
CS_Release\
    CsgoProjectLauncher.exe
    csgo\
    bin\
    ...
```

Close the game and the launcher before you publish. If a file changes while it
is being read or uploaded, the builder now stops and tells you which file, so
nothing wrong gets published, but you will have to run it again.

## What is left out of a release

Three things decide what is not published.

1. **Your ticked list.** "Choose excluded files..." opens the release folder
   and you tick what must not ship. Ticking a folder leaves out everything in
   it. The list is saved and used every time.

2. **Places that are always left out**, ticked or not:
   - `csgo_gc/mint_bridge.txt` and `csgo_gc/mint_outbox.txt` (written by the
     launcher while it is open)
   - the `logs` folder at the top, and `csgo/logs`

3. **Names that are always left out**, wherever they are, upper or lower case:
   - `*.tmp`, `*.log`, `console.log`
   - `*.dmp`, `*.mdmp` (crash dumps)
   - `*.part` (half-finished downloads)
   - `*.bak`, and anything with `.bak_` or `.bak.` in its name
   - `backup_round*.txt` (round backups the game writes during a match)
   - `voice_ban.dt` (a player's own mute list)
   - any folder called `screenshots`

The log shows exactly what was left out by these rules on each run, and
`manifest.json` records it too (`excluded_paths`, `excluded_patterns` and
`pattern_excluded_found`).

The built-in lists are near the top of `manifest_core.py`
(`ALWAYS_EXCLUDED_PATHS` and `ALWAYS_EXCLUDED_NAME_PATTERNS`).

Remember: when a file that was published stops being published, the installer
deletes it from every player's PC on their next update.

## Every release

1. Close the game and the launcher. Get the release folder ready.
2. Open `CsgoProjectManifestBuilder.exe`.
3. Type the new version number. It must be higher than the one that is live.
4. Check the release folder and the Cloudflare boxes (they are remembered).
5. Click **Build & Publish Release**.

What happens, in order:

1. It reads what is live now. If it cannot, it stops and nothing has changed.
2. It checks the version number, and lists in the log every file that is new
   and every file that will be removed from players' PCs.
3. It works out a checksum for every file. Files that have not changed since
   last time are not read again (see "Speed" below).
4. It marks what is exactly Valve's. That is never uploaded.
5. It uploads the new or changed files.
6. It puts the new `manifest.json` live. From this moment players update to
   the new version.
7. It puts the new `release_config.json` live.
8. Last, it clears old files out of storage.

If anything fails or you stop it, the message ends with **WHERE THE RELEASE
STANDS**, which says in plain words what players can and cannot see. Running
the release again carries on from where it stopped; nothing is uploaded twice.

## Questions it may ask

The program asks before going ahead when something looks wrong. Answering No
always stops with nothing changed (for the clean-up question, No just skips
the clean-up).

- **The version is not higher than the live one.**
- **New files in an odd place.** New files directly in the top folder, `csgo`,
  `csgo\cfg` or `csgo_gc`, or in a top folder that was never published before.
  These are the places the game and launcher drop files while they run. If a
  file in the list should not ship, answer No and tick it in the picker.
- **Many files would be removed.** With a loud warning if the release has a
  fifth fewer files than the live one, which usually means the wrong folder
  or a half-copied one.
- **The clean-up wants to delete more than about a fifth of what is stored.**

On the command line each of these needs a flag instead; run
`python build_manifest_cli.py --help` to see them.

## Valve's own files

What is exactly Valve's comes only from the player's CS:GO in Steam. Valve files
that we changed, CS2 content and the extra maps come from us, as finished files.

- The builder compares content, wherever a file lies, also with what is inside
  Valve's packs and maps. What it finds gets `from_csgo` in the list and is never
  uploaded. A small file that is a piece of a Valve file also gets `made_from`,
  and the installer cuts it out of CS:GO on the player's PC.
- The loose Dust II copies (4,660 files) are on the list for good, whether the
  release folder has them or not. Nobody gets them new, as the map holds the same.
  If they left the list, installers would delete them from players' PCs.
- Without one of the four lists the release stops. The first two only have to be made
  again if Valve changes CS:GO: first `python csgo_base.py "<untouched CS:GO>"`,
  then `python csgo_pieces.py "<untouched CS:GO>"`. Both write what they knew before into
  `csgo_earlier.json.gz` first, by themselves. Never delete or empty that one: it is how
  the builder knows an old Valve file, and stops instead of uploading it.
  The memory notes which two lists it belongs to: copy all three together, or the
  release stops. If an old list is gone when it should be made again, that stops too:
  put it back from a backup first.
- After the lists were made again, BUILD THE BUILDER'S WINDOW AGAIN
  (`build_manifest_builder.bat`). It carries its own copy of the lists and goes on using the old ones otherwise.
- The published list is compared too. A file marked as Valve's there that this builder
  takes for ours stops the release. Another file in a place that was Valve's is asked
  about: yes only if we changed it. On the command line it stops, unless
  `--allow-valve-place-now-ours` is given; `--yes` is not enough for this one.
- `python csgo_pieces.py "<CS:GO>" manifest.json` proves every piece in a list.
- What is published about the old full download (.7z) is carried on, so installers
  from before this still work. No new one is made.

## Putting out a new installer

Players are only offered a newer installer when `release_config.json` names
it. You no longer edit that file by hand.

1. Build the installer with `BUILD INSTALLER.bat`. It shows the checksum and
   copies it.
2. Upload `CsgoProjectInstaller.exe` to the website or the bucket, at an
   address that starts with `https://`.
3. In the Manifest Builder, in the card "Installer offered to players", fill in:
   - **Installer version**, for example `0.0.1`
   - **Installer download address**, the https address from step 2
   - **Installer checksum (SHA-256)**, the 64 characters from step 1
4. Publish a release (an ordinary patch is fine).

All three must be filled in, or none. Once published they are carried into
every later release, so you only type them again for the next new installer.
The log of every release says which installer is being offered, or that none is.

## Speed

- **Hash cache.** The program remembers each file's size, modified time and
  checksum in `%APPDATA%\CsgoProjectManifestBuilder\hash_cache.json`.
  A file whose size and modified time are both unchanged is not read again.
  The first release after this update still reads everything once.
  Tick **"Re-check every file this time"** if you ever doubt it, for example
  after restoring files with a tool that keeps old dates.
- **Gzip level** is 6 by default (it was 9). A saved 9 is changed to 6 once;
  if you type 9 back in, it stays.
- Files that are already compressed (video, pictures, sound, .cab) are
  wrapped at the fastest level.
- The same content under two different paths is uploaded once.

## Storage layout

```text
manifest.json
release_config.json
files\
    ab\
        cd\
            abcdef....gz
```

Each file is stored once under its checksum. A file that has not changed
between releases is not uploaded again. Old files are removed by the clean-up,
but the files of the release before this one are kept for one more release, so
a player who is part-way through an update does not hit missing files.

## Security

The Cloudflare keys typed into the Manifest Builder can write to the buckets.
They are saved on this PC, in plain text, in
`%APPDATA%\CsgoProjectManifestBuilder\settings.json`. Treat that file as a
secret. They are never written into `release_config.json` or the installer.

Use a Cloudflare token that can only read and write the buckets this tool uses.

## Limits to know about

- If one very large file changes, players download that whole file again.
- The hash cache trusts a file whose size and modified time are both exactly
  as before. Changing a file's contents without changing either is very rare,
  and "Re-check every file this time" covers it.
