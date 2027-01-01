# CS:GO Project manifest builder: code guide

A Python program that puts an update out. `build_manifest_gui.py` is the window, `manifest_core.py` does the work.

Every file also says at the top what it does, and the bigger functions have a note above them. Three words in capitals have a fixed meaning in the code:

- **UNFINISHED** - not done. The code is commented out, and the note says what is missing.
- **NOT CONNECTED** - it works, but nothing in this release uses it. Most of it was called by our staff screens, which are not in here.
- **NOT USED** - old code that was replaced, kept because a test or another file still mentions it.

Dates in the notes are the day something was made or changed. "Review" means a second person read the change.

Some notes mention a file that is not in this release: our own plans (names in capitals that end in .md) and the scripts for our own servers. You don't need them.

## What happens when you press Build

1. It reads every file of your release folder and works out its fingerprint. Files that did not change since last time are not read again.
2. It leaves out what is exactly Valve's (`valve_stays_out.py`), so you never hand out the game itself.
3. It uploads the files that are new.
4. Only when all of them are there, it changes the list that players read. If it stops half way, players notice nothing.

## Where to change common things

| You want to | Go to |
| --- | --- |
| What is left out of a release by itself | `manifest_core.py`, near the top |
| The place the files go to | the window itself. It keeps your keys on your own PC |
| How Valve's files are recognised | `csgo_base.py`, and `csgo_pieces.py` for files that are cut out of packs |

## Every file

Pictures, fonts, other people's code and generated word lists are left out.

### The top folder

| File | What it does |
| --- | --- |
| build_manifest_builder.bat | Builds the manifest builder into one program you can double-click. Needs Python on the PC that builds it. |
| build_manifest_cli.py | The same as the window, for the command line. |
| build_manifest_gui.py | The window of the manifest builder. |
| csgo_base.py | Which files of a release are CS:GO's own. |
| csgo_earlier.py | Every earlier CS:GO, so an old Valve file never counts as ours. |
| csgo_pieces.py | Valve's files under another name or lying loose. |
| CsgoProjectManifestBuilder.spec | How the program is packed into one file. |
| GUIDE.md | Every step of putting an update out. |
| manifest_core.py | CS:GO Project - Manifest Builder: the shared engine: everything that actually builds and publishes a release lives in this one file. |
| test_csgo_base.py | Checks for csgo_base.py: python test_csgo_base.py. |
| test_valve_stays_out.py | Checks for the builder's stop: python test_valve_stays_out.py. |
| valve_stays_out.py | The builder's stop: what is exactly Valve's is never uploaded. |
