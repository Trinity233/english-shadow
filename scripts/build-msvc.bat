@echo off
setlocal
call "C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul
set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"

rem Windows SDK paths are declared explicitly because vcvars cannot query the
rem registry in this sandbox (reg.exe is blocked by security policy).
rem Update SDKVER if a different Windows SDK version is installed.
set "SDK=C:\Program Files (x86)\Windows Kits\10"
set "SDKVER=10.0.26100.0"
echo [info] Windows SDK version: %SDKVER%

set "LIB=%LIB%;%SDK%\Lib\%SDKVER%\um\x64;%SDK%\Lib\%SDKVER%\ucrt\x64"
set "INCLUDE=%INCLUDE%;%SDK%\Include\%SDKVER%\shared;%SDK%\Include\%SDKVER%\ucrt;%SDK%\Include\%SDKVER%\um;%SDK%\Include\%SDKVER%\winrt;%SDK%\Include\%SDKVER%\cppwinrt"

cd /d "%~dp0.."
if errorlevel 1 exit /b 1
call npm run tauri build -- --debug --no-bundle
endlocal
