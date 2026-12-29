@echo off
rem Starts the JC3 map editor. Refreshes Godot's script class cache first (a few seconds), so a moved or new script never
rem leaves a blank window. Arguments go to the editor, e.g.  start_editor.cmd --project=projects\my_island.jc3proj
rem Paths are only ever expanded inside quotes and never inside ( ) blocks: a folder name may hold & ) ^ or %.
setlocal
title JC3 map editor
cd /d "%~dp0"
for %%I in ("%~dp0..") do set "GODOT_DIR=%%~fI"
set "GODOT=%GODOT_DIR%\Godot_v4.8-stable_win64.exe"
set "GODOT_CONSOLE=%GODOT_DIR%\Godot_v4.8-stable_win64_console.exe"
if not exist "%GODOT%" goto no_godot
if not exist "%~dp0project.godot" goto no_project
if not exist "%GODOT_CONSOLE%" set "GODOT_CONSOLE=%GODOT%"
rem The import is a Godot run of its own: it writes its engine log beside the other tools' logs, not into the editor's user-data logs folder (it would rotate the log of the last session away).
if not exist "%~dp0..\..\build\logs" mkdir "%~dp0..\..\build\logs"
echo Preparing the map editor (refreshing Godot's import cache: seconds, or a few minutes on the first start)...
"%GODOT_CONSOLE%" --headless --path "%~dp0." --log-file "%~dp0..\..\build\logs\import__godot.log" --import >nul 2>&1
rem Godot only knows the primary monitor's scale; on a monitor with another one Windows would stretch the editor's picture (tiny or blurred). This layer
rem gives it each monitor's real pixels. boot.gd takes it out of the environment again, so the game and the tools do not inherit it.
if defined __COMPAT_LAYER set "__COMPAT_LAYER=%__COMPAT_LAYER% HighDpiAware"
if not defined __COMPAT_LAYER set "__COMPAT_LAYER=HighDpiAware"
start "" "%GODOT%" --path "%~dp0." -- %*
exit /b 0

:no_godot
echo.
echo The map editor cannot start: Godot 4.8 is not where it looks for it.
echo.
echo It needs this file (and its _console twin next to it):
echo   "%GODOT%"
echo.
echo Download Godot 4.8 (standard, Windows 64-bit) from godotengine.org and put both exe files of the zip into that
echo folder, without renaming them. Another Godot version does not work. Or run the setup again: its Godot step does this.
echo If you opened this file from inside a zip, extract the whole zip first and start it from there.
echo.
pause
exit /b 1

:no_project
echo.
echo The map editor cannot start: its files are not next to this script.
echo   "%~dp0project.godot" is missing.
echo.
echo If you opened this file from inside a zip, extract the whole zip first and start it from there. Otherwise run the setup again (Repair).
echo.
pause
exit /b 1
