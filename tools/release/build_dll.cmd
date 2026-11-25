@echo off
rem Builds the hook DLL for a release, apart from the developer's build folder (tools\build-mod.cmd keeps using build\mod).
rem Called by tools\release\make_release.py, which sets JC3_VS to the Visual Studio folder it found (JC3_VS, else vswhere).
rem Usage: build_dll.cmd <mod source folder> <build folder> [version a.b.c]
setlocal
if "%~2"=="" goto usage
if not defined JC3_VS goto usage
if not exist "%JC3_VS%\VC\Auxiliary\Build\vcvars64.bat" goto novs
set "PATH=%JC3_VS%\Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin;%JC3_VS%\Common7\IDE\CommonExtensions\Microsoft\CMake\Ninja;%PATH%"
call "%JC3_VS%\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 exit /b 1
cmake -S "%~1" -B "%~2" -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo "-DJC3MOD_VERSION=%~3"
if errorlevel 1 exit /b 1
rem Below normal priority and half the cores: the PC stays usable, and a game on it stays smooth.
set /a JOBS=%NUMBER_OF_PROCESSORS% / 2
if %JOBS% lss 1 set JOBS=1
start "" /b /wait /belownormal cmake --build "%~2" --target jc3mod -j %JOBS%
exit /b %errorlevel%

:usage
echo usage: set JC3_VS=^<Visual Studio folder^>, then build_dll.cmd SRC OUT [VERSION]
exit /b 2

:novs
echo ERROR: no Visual Studio at "%JC3_VS%" - set JC3_VS to the Visual Studio folder
exit /b 1
