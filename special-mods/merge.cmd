@echo off
rem JC3 mod merger launcher. Lives in <game>\special-mods\ (copied there by `modmerge.py init`).
rem No arguments: opens the selection window. With arguments: the command line, e.g.
rem   merge.cmd list          merge.cmd install island          merge.cmd rollback
setlocal
set "GAME=%~dp0.."
set "TOOL=%GAME%\workspace\tools\modmerge.py"
if not exist "%TOOL%" (echo modmerge.py not found at %TOOL% & pause & exit /b 1)
rem The Python the setup made for the editor (workspace\.venv, with numpy) if there is one, else python from PATH.
set "PY=%GAME%\workspace\.venv\Scripts\python.exe"
if not exist "%PY%" (
  where python >nul 2>nul || (echo Python 3 is needed: https://www.python.org/ & pause & exit /b 1)
  set "PY=python"
)
if "%~1"=="" (
  "%PY%" "%TOOL%" --root "%GAME%" gui
  if errorlevel 1 pause
) else (
  "%PY%" "%TOOL%" --root "%GAME%" %*
)
