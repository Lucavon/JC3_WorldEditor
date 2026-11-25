@echo off
rem Builds workspace\mod into workspace\build\mod (Release, x64, Ninja).
rem Usage: tools\build-mod.cmd [install]   -- "install" also copies dinput8.dll (and jc3mod.ini if missing) into the game folder.
setlocal
set "WS=%~dp0.."
rem Visual Studio with the C++ tools: JC3_VS if set, else the newest install vswhere knows (tools/native/build.py looks the same way).
set "VS=%JC3_VS%"
if defined VS goto have_vs
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" goto no_vs
for /f "usebackq delims=" %%i in (`"%VSWHERE%" -latest -prerelease -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS=%%i"
if not defined VS goto no_vs
:have_vs
set "PATH=%VS%\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin;%VS%\Common7\IDE\CommonExtensions\Microsoft\CMake\Ninja;%PATH%"
call "%VS%\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1
cmake -S "%WS%\mod" -B "%WS%\build\mod" -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo || exit /b 1
cmake --build "%WS%\build\mod" || exit /b 1
if /i "%~1"=="install" (
    rem Full path: from Git Bash, a plain "find" can resolve to the Unix find and the check silently passes.
    tasklist /fi "imagename eq JustCause3.exe" | "%SystemRoot%\System32\find.exe" /i "JustCause3.exe" >nul && (echo ERROR: JustCause3.exe is running and locks dinput8.dll - quit the game first.& exit /b 1)
    cmake --install "%WS%\build\mod" --prefix "%WS%\.." || exit /b 1
)
exit /b 0

:no_vs
echo ERROR: no Visual Studio with the C++ tools found - install it, or set JC3_VS to its folder.
exit /b 1
