
AOT 3 Audio Mod Installer

A simple and lightweight tool designed to easily install audio mods that replace or modify cutscene audio in the game.

Features

• Easy Installation: Quickly apply custom cutscene audio mods without manually replacing game files.
• All-in-One Package: Ready-to-use executable available in the Releases section (includes FFmpeg).
• Open Source: Includes the Python source scripts (aot3_audio_tool_v4.py, aot3_mod_installer_mini.py) and the build script (build_mini.bat).

How to Use (For Players)

1. Go to the Releases page on the right side of this repository.
2. Download the latest .zip archive (which already includes ffmpeg.exe).
3. Extract the .zip archive into a folder on your PC.
4. Run the executable and follow the on-screen instructions to select your game directory and install your cutscene audio mod.

Running from Source (For Developers)

If you want to run or build the tool directly from the source code:
1. Requirements:
	• Python 3.x installed on your system.
	• FFmpeg (ffmpeg.exe placed in the same folder as the scripts, or added to your system PATH).
2. Run the script:bash
python aot3_mod_installer_mini.py

3. Build the executable (Windows):
Run build_mini.bat to compile the project into a standalone executable.


