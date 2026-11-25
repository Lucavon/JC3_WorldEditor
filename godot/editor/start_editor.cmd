@echo off
rem Starts the JC3 map editor. Refreshes Godot's script class cache first (a few seconds), so a moved or new script never
rem leaves a blank window. Arguments go to the editor, e.g.  start_editor.cmd --project=projects\my_island.jc3proj
setlocal
cd /d "%~dp0"
rem The import is a Godot run of its own: it writes its engine log beside the other tools' logs, not into the editor's user-data logs folder (it would rotate the log of the last session away).
if not exist "%~dp0..\..\build\logs" mkdir "%~dp0..\..\build\logs"
"%~dp0..\Godot_v4.7.2-stable_win64_console.exe" --headless --path "%~dp0." --log-file "%~dp0..\..\build\logs\import__godot.log" --import >nul 2>&1
start "" "%~dp0..\Godot_v4.7.2-stable_win64.exe" --path "%~dp0." -- %*
