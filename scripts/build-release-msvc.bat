@echo off
setlocal
call "C://Program Files (x86)//Microsoft Visual Studio//18//BuildTools//VC//Auxiliary//Build//vcvars64.bat" >nul
set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
set "SDK=C://Program Files (x86)\Windows Kits\10"
set "SDKVER=10.0.26100.0"
set "LIB=%LIB%;%SDK%\Lib\%SDKVER%\um\x64;%SDK%\Lib\%SDKVER%\ucrt\x64"
set "INCLUDE=%INCLUDE%;%SDK%\Include\%SDKVER%\shared;%SDK%\Include\%SDKVER%\ucrt;%SDK%\Include\%SDKVER%\um;%SDK%\Include\%SDKVER%\winrt;%SDK%\Include\%SDKVER%\cppwinrt"

cd /d "%~dp0.."
if errorlevel 1 exit /b 1
call npm run build
if errorlevel 1 exit /b 1
cd /d "%~dp0..\src-tauri"
rem 必须显式开启 tauri/custom-protocol：Tauri 2 未开启该 feature 时 is_dev()=true，release exe 会错误连接 devUrl(127.0.0.1:5173)
cargo build --release --offline --features tauri/custom-protocol --bin english-shadow
if errorlevel 1 exit /b 1
echo [OK] Release binary: %CD%\target\release\english-shadow.exe
endlocal
