@echo off
rem Builds a single AOT3ModInstaller.exe that installs/uninstalls any mod .zip
rem made with AOT3 Audio Tool. It cannot create or edit mods.
rem Put these files in the same folder first:
rem    aot3_mod_installer_mini.py
rem    aot3_audio_tool_v4.py
rem    ffmpeg.exe     (needed for mods that put audio into a clip)
rem Then double-click this file. Needs Python installed.

if not exist ffmpeg.exe (
  echo ffmpeg.exe not found in this folder. Copy it here and run again.
  pause
  exit /b 1
)

python -m pip install --upgrade pyinstaller
python -m PyInstaller --onefile --windowed --name AOT3ModInstaller --add-binary "ffmpeg.exe;." aot3_mod_installer_mini.py

echo.
echo Finished. Your installer is: dist\AOT3ModInstaller.exe
pause
