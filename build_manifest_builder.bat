@echo off
rem Builds the manifest builder into one program you can double-click. Needs
rem Python on the PC that builds it.
setlocal EnableExtensions
set "PYTHONUTF8=1"
title CS:GO Project Manifest Builder - EXE Builder

echo.
echo =================================================
echo       CS:GO PROJECT MANIFEST BUILDER
echo =================================================
echo.
cd /d "%~dp0"

if not exist "build_manifest_gui.py" (
    echo ERROR: build_manifest_gui.py was not found in:
    echo %CD%
    pause
    exit /b 1
)

rem 7 Oct 2026: the window now needs manifest_core.py beside it (the shared
rem engine). PyInstaller picks it up by itself because build_manifest_gui.py
rem imports it; this only makes a missing file a clear message.
rem Also 7 Oct 2026: this file was saved with Unix line endings, which can
rem make Windows lose track of the labels at the bottom. It now has Windows
rem line endings.
if not exist "manifest_core.py" (
    echo ERROR: manifest_core.py was not found in:
    echo %CD%
    echo It must sit beside build_manifest_gui.py.
    pause
    exit /b 1
)

echo [1/4] Finding Python...
rem 10 Nov 2026: the second check below is "if not errorlevel 1", which is read
rem when that line runs. It was "if %%errorlevel%%==0", which inside brackets is
rem read too early and still held the answer from "where py", so a PC that has
rem only "python" was told Python was not found.
where py >nul 2>&1
if %errorlevel%==0 (
    set "PY=py"
) else (
    where python >nul 2>&1
    if not errorlevel 1 (
        set "PY=python"
    ) else (
        echo ERROR: Python 3 was not found.
        pause
        exit /b 1
    )
)

%PY% -c "import sys; print('Python', sys.version.split()[0])"
if errorlevel 1 goto :python_error

echo.
for %%F in (csgo_files.json csgo_pieces.json.gz csgo_left_out.json.gz csgo_earlier.json.gz) do if not exist "%%F" (
    echo ERROR: %%F was not found beside this file.
    echo Without it Valve's own files would be uploaded. See GUIDE.md.
    pause
    exit /b 1
)

echo [2/4] Installing build dependencies...
%PY% -m pip install --upgrade pyinstaller boto3
if errorlevel 1 goto :pip_error

echo.
echo [3/4] Cleaning previous build...
if exist "build" rmdir /s /q "build"
if exist "dist" rmdir /s /q "dist"

echo.
echo [4/4] Building CsgoProjectManifestBuilder.exe...
echo.

set "ICON_ARG="
if exist "assets\cs.ico" set "ICON_ARG=--icon=assets\cs.ico"

%PY% -m PyInstaller ^
    --noconfirm ^
    --clean ^
    --onefile ^
    --windowed ^
    --name "CsgoProjectManifestBuilder" ^
    --add-data "csgo_files.json;." ^
    --add-data "csgo_pieces.json.gz;." ^
    --add-data "csgo_left_out.json.gz;." ^
    --add-data "csgo_earlier.json.gz;." ^
    %ICON_ARG% ^
    "build_manifest_gui.py"

if errorlevel 1 goto :build_error

echo.
echo =================================================
echo              BUILD COMPLETE
echo =================================================
echo.
echo Manifest Builder:
echo %CD%\dist\CsgoProjectManifestBuilder.exe
echo.
echo Developer settings are saved in:
echo %%APPDATA%%\CsgoProjectManifestBuilder\settings.json
echo.
echo R2 write credentials are never included in release_config.json.
echo.
pause
exit /b 0

:python_error
echo ERROR: Python could not be started.
pause
exit /b 1

:pip_error
echo ERROR: Could not install PyInstaller and/or boto3.
pause
exit /b 1

:build_error
echo.
echo =================================================
echo                 BUILD FAILED
echo =================================================
echo.
pause
exit /b 1
