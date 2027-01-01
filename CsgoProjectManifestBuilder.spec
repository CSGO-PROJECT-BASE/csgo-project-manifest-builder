# -*- mode: python ; coding: utf-8 -*-

a = Analysis(
    ['build_manifest_gui.py'],
    pathex=[],
    binaries=[],
    # Without these four the builder refuses to make a release (valve_stays_out.py).
    datas=[('csgo_files.json', '.'), ('csgo_pieces.json.gz', '.'), ('csgo_left_out.json.gz', '.'), ('csgo_earlier.json.gz', '.')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='CsgoProjectManifestBuilder',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
