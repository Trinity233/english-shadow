@echo off
setlocal
call "C:/Program Files (x86)/Microsoft Visual Studio/18/BuildTools/VC/Auxiliary/Build/vcvars64.bat" >nul
set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
set "SDK=C:/Program Files (x86)/Windows Kits/10"
set "SDKVER=10.0.26100.0"
set "LIB=%LIB%;%SDK%\Lib\%SDKVER%\um\x64;%SDK%\Lib\%SDKVER%\ucrt\x64"
set "INCLUDE=%INCLUDE%;%SDK%\Include\%SDKVER%\shared;%SDK%\Include\%SDKVER%\ucrt;%SDK%\Include\%SDKVER%\um;%SDK%\Include\%SDKVER%\winrt;%SDK%\Include\%SDKVER%\cppwinrt"
cd /d "%~dp0..\src-tauri"
if errorlevel 1 exit /b 1
cargo test --offline --bin english-shadow %1 -- --nocapture
endlocal
