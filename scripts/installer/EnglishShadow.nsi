; English Shadow 正式版 Windows 安装脚本（NSIS 3.10，Unicode，单用户安装无需 UAC）
; 由 scripts/build_installer.py 通过 /DSTAGE_DIR /DOUTFILE /DAPPVERSION 注入路径与版本。
; 安装内容：release exe（内嵌前端）+ libmpv-2.dll（官方 LGPL 构建）+  ffmpeg/ + ai/（含自包含 runtime-python）、
;           README、THIRD_PARTY_NOTICES、卸载程序。
; 用户数据（%LOCALAPPDATA%\EnglishShadow 下的资料库/模型/设置）不随卸载删除。

Unicode true

!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "WordFunc.nsh"

!ifndef STAGE_DIR
  !error "必须通过 /DSTAGE_DIR= 指定便携组装目录"
!endif
!ifndef OUTFILE
  !error "必须通过 /DOUTFILE= 指定输出安装包路径"
!endif
!ifndef APPVERSION
  !define APPVERSION "1.1.1"
!endif

!define APPNAME "English Shadow"
!define REGROOT "Software\EnglishShadow"
!define UNINSTKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\EnglishShadow"
!define WEBVIEW2_KEY64 "SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
!define WEBVIEW2_KEY32 "SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

Name "${APPNAME} ${APPVERSION}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\EnglishShadow"
InstallDirRegKey HKCU "${REGROOT}" "InstallDir"
RequestExecutionLevel user
; 默认折叠安装详情，并抑制 3000+ 文件的逐行刷屏（用户仍可点“显示详细信息”查看关键步骤）
ShowInstDetails hide
ShowUninstDetails hide
SetCompressor /SOLID lzma
SetOverwrite on

VIProductVersion "${APPVERSION}.0"
VIAddVersionKey /LANG=2052 "ProductName" "${APPNAME}"
VIAddVersionKey /LANG=2052 "FileDescription" "${APPNAME} 正式版安装程序"
VIAddVersionKey /LANG=2052 "FileVersion" "${APPVERSION}.0.0.0"
VIAddVersionKey /LANG=2052 "LegalCopyright" "English Shadow"

!define MUI_FINISHPAGE_RUN "$INSTDIR\EnglishShadow.exe"
!define MUI_FINISHPAGE_RUN_TEXT "立即启动 English Shadow"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_UNPAGE_FINISH

!insertmacro MUI_LANGUAGE "SimpChinese"

LangString DESC_MAIN ${LANG_SIMPCHINESE} "安装 English Shadow 主程序、FFmpeg 媒体工具与自包含 Python AI 运行时。"
LangString UNINST_CONFIRM ${LANG_SIMPCHINESE} "确定要卸载 English Shadow 吗？您的项目资料库、模型与设置将保留在 %LOCALAPPDATA%\EnglishShadow\。"

Var /GLOBAL ES_LOG_TS
Var /GLOBAL ES_PREV_VERSION
Var /GLOBAL ES_CLOSE_METHOD
Var /GLOBAL ES_SILENT_MODE

; 辅助函数同时供安装段（无前缀）与卸载段（un. 前缀）使用；
; NSIS 规定卸载段只能调用以 "un." 开头的函数。
!macro DEFINE_ES_HELPERS PFX
Function ${PFX}InitLogTimestamp
  nsExec::ExecToStack 'powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command "[Console]::Out.Write((Get-Date -Format yyyy-MM-dd_HH-mm-ss))"'
  Pop $0
  Pop $1
  StrCmp $0 0 +3
    StrCpy $ES_LOG_TS "no-timestamp"
    Return
  StrCpy $ES_LOG_TS "$1"
FunctionEnd

; 辅助：精确终止当前 $INSTDIR 下运行的所有旧版进程（含自包含 python/sidecar/asr_worker）
; 返回值 $0：0=已全部停止，1=仍有进程占用（调用方必须中止安装，避免半覆盖）
Function ${PFX}CloseInstalledProcesses
  ; 优先使用 PowerShell 按 ExecutablePath 前缀精确匹配本安装目录，避免误杀便携版或其他 Python 进程
  nsExec::ExecToStack "powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command $\"$$d = '$INSTDIR'; Get-CimInstance Win32_Process | Where-Object { $$_.ExecutablePath -and $$_.ExecutablePath.StartsWith($$d, [System.StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue }; exit 0$\""
  Pop $0
  Pop $1
  StrCmp $0 0 ps_ok
    ; 回退：仅终止 EnglishShadow.exe 及其子进程树（/T），不误杀系统其他 python.exe
    ExecWait 'taskkill.exe /F /IM "EnglishShadow.exe" /T' $0
    StrCpy $ES_CLOSE_METHOD "taskkill-fallback"
    Goto wait_handles
  ps_ok:
    StrCpy $ES_CLOSE_METHOD "path-exact"

  wait_handles:
  Sleep 1200

  ; 复核：用 PowerShell 退出码表达是否仍有存活进程（0=无，1=仍有），避免解析 stdout 的换行/BOM 差异
  nsExec::ExecToStack "powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -Command $\"$$d = '$INSTDIR'; if (@(Get-CimInstance Win32_Process | Where-Object { $$_.ExecutablePath -and $$_.ExecutablePath.StartsWith($$d, [System.StringComparison]::OrdinalIgnoreCase) }).Count -eq 0) { exit 0 } else { exit 1 }$\""
  Pop $0
  Pop $1
  StrCmp $0 0 closed_ok
    StrCpy $0 "1"
    Return
  closed_ok:
    StrCpy $0 "0"
FunctionEnd
!macroend

!insertmacro DEFINE_ES_HELPERS ""
!insertmacro DEFINE_ES_HELPERS "un."

; 辅助：追加 ASCII 安装/卸载日志到版本化日志 installer-<version>.log。
; 使用 nsExec + cmd 追加，避免 NSIS 文件句柄/标签作用域问题，也避开被其他进程锁定的旧 installer.log。
!macro ES_LOG_LINE TAG MSG
  CreateDirectory "$LOCALAPPDATA\EnglishShadow\logs"
  nsExec::ExecToStack 'cmd.exe /c echo $ES_LOG_TS :: ${MSG} >>"$LOCALAPPDATA\EnglishShadow\logs\installer-${APPVERSION}.log"'
  Pop $0
  Pop $1
!macroend

; ---------------------------------------------------------------------------
; 辅助：清理旧版程序目录中的已知文件与子目录（不触碰 %LOCALAPPDATA%\EnglishShadow）
; ---------------------------------------------------------------------------
Function CleanLegacyProgramFiles
  Delete "$INSTDIR\EnglishShadow.exe"
  Delete "$INSTDIR\libmpv-2.dll"
  Delete "$INSTDIR\Uninstall.exe"
  Delete "$INSTDIR\README.md"
  Delete "$INSTDIR\README-便携版说明.txt"
  Delete "$INSTDIR\THIRD_PARTY_NOTICES.md"
  RMDir /r "$INSTDIR\ai"
  RMDir /r "$INSTDIR\ffmpeg"
  RMDir /r "$INSTDIR\licenses"
  ClearErrors
FunctionEnd

Function .onInit
  Call InitLogTimestamp
  IfSilent es_silent_mode
    StrCpy $ES_SILENT_MODE "gui"
    Goto silent_done
  es_silent_mode:
    StrCpy $ES_SILENT_MODE "silent"
  silent_done:

  ; 检测 WebView2 Runtime：同时覆盖 64 位与 WOW6432Node 注册表视图；静默安装不弹窗
  ReadRegStr $0 HKLM "${WEBVIEW2_KEY64}" "pv"
  StrCmp $0 "" 0 webview_ok
    ReadRegStr $0 HKLM "${WEBVIEW2_KEY32}" "pv"
  StrCmp $0 "" 0 webview_ok
    IfSilent webview_ok 0
      MessageBox MB_ICONINFORMATION|MB_OK "未检测到 Microsoft Edge WebView2 Runtime。安装后请先安装 WebView2 Runtime 再启动 English Shadow。"
  webview_ok:

  ; 版本检测与覆盖提示（静默安装完全跳过弹窗）
  ReadRegStr $ES_PREV_VERSION HKCU "${UNINSTKEY}" "DisplayVersion"
  StrCmp $ES_PREV_VERSION "" no_prev_version
  ${VersionCompare} "${APPVERSION}" "$ES_PREV_VERSION" $2
  IntCmp $2 1 0 upgrade_detected
    ; $2 = 0（相同）或 2（安装包更旧）：警告式确认，防止误降级
    IfSilent no_prev_version 0
      MessageBox MB_YESNO|MB_ICONEXCLAMATION \
        "检测到已安装 English Shadow $ES_PREV_VERSION，与本次安装包 ${APPVERSION} 相同或更新。$\r$\n继续安装会覆盖程序目录为 ${APPVERSION}（项目资料库、模型与设置保留）。$\r$\n$\r$\n仍要继续吗？" \
        IDYES no_prev_version
      Abort
  upgrade_detected:
    ; $2 = 1：正常升级
    IfSilent no_prev_version 0
      MessageBox MB_OKCANCEL|MB_ICONINFORMATION \
        "检测到已安装 English Shadow $ES_PREV_VERSION，本次将升级到 ${APPVERSION}。$\r$\n升级会自动关闭正在运行的旧版程序，覆盖程序文件；项目资料库、模型与设置完整保留。$\r$\n$\r$\n是否继续？" \
        IDOK no_prev_version
      Abort
  no_prev_version:
FunctionEnd

Section "${APPNAME}" SEC_MAIN
  SectionIn RO
  SetDetailsPrint textonly
  !insertmacro ES_LOG_LINE START "install start version=${APPVERSION} prev=$ES_PREV_VERSION mode=$ES_SILENT_MODE dir=$INSTDIR"

  ; 升级/修复场景：先关闭安装目录内所有旧版进程，防止文件占用造成半覆盖
  IfFileExists "$INSTDIR\EnglishShadow.exe" 0 skip_close
    Call CloseInstalledProcesses
    StrCmp $0 0 close_ok
      !insertmacro ES_LOG_LINE ABORT "install ABORTED reason=old_processes_in_use method=$ES_CLOSE_METHOD"
      Abort "旧版 English Shadow 仍在运行（含后台 AI/FFmpeg 子进程），无法安全覆盖安装。$\r$\n请正常退出软件并等待后台任务结束后重试；若使用静默安装，请先手动结束 EnglishShadow.exe 及其 python 子进程。"
    close_ok:
      !insertmacro ES_LOG_LINE CLOSED "install old processes closed method=$ES_CLOSE_METHOD"
  skip_close:

  ; 清理旧版独有文件，避免新旧程序文件混装
  Call CleanLegacyProgramFiles
  !insertmacro ES_LOG_LINE CLEAN "install legacy program files cleaned"

  SetOutPath "$INSTDIR"
  File /r "${STAGE_DIR}\*"

  ; 安装位置与卸载入口（写入当前用户注册表，不触发 UAC）
  WriteRegStr HKCU "${REGROOT}" "InstallDir" "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  WriteRegStr HKCU "${UNINSTKEY}" "DisplayName" "${APPNAME} ${APPVERSION}"
  WriteRegStr HKCU "${UNINSTKEY}" "DisplayVersion" "${APPVERSION}"
  WriteRegStr HKCU "${UNINSTKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNINSTKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegStr HKCU "${UNINSTKEY}" "DisplayIcon" "$INSTDIR\EnglishShadow.exe,0"
  WriteRegStr HKCU "${UNINSTKEY}" "Publisher" "English Shadow"
  WriteRegStr HKCU "${UNINSTKEY}" "InstallLocation" "$INSTDIR"
  WriteRegDWORD HKCU "${UNINSTKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTKEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  WriteRegDWORD HKCU "${UNINSTKEY}" "EstimatedSize" $0

  ; 桌面与开始菜单快捷方式
  CreateShortCut "$DESKTOP\${APPNAME}.lnk" "$INSTDIR\EnglishShadow.exe" "" "$INSTDIR\EnglishShadow.exe" 0
  CreateDirectory "$SMPROGRAMS\${APPNAME}"
  CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME}.lnk" "$INSTDIR\EnglishShadow.exe" "" "$INSTDIR\EnglishShadow.exe" 0
  CreateShortCut "$SMPROGRAMS\${APPNAME}\卸载 ${APPNAME}.lnk" "$INSTDIR\Uninstall.exe" "" "$INSTDIR\Uninstall.exe" 0

  DetailPrint "已安装 ${APPNAME} ${APPVERSION} 至 $INSTDIR"
  DetailPrint "项目资料库、模型与设置保留在 %LOCALAPPDATA%\EnglishShadow"
  !insertmacro ES_LOG_LINE DONE "install done version=${APPVERSION} dir=$INSTDIR"
SectionEnd

Section "Uninstall"
  SetDetailsPrint textonly
  Call un.InitLogTimestamp
  !insertmacro ES_LOG_LINE USTART "uninstall start dir=$INSTDIR"

  IfSilent un_silent
    MessageBox MB_YESNO|MB_ICONQUESTION "$(UNINST_CONFIRM)" IDYES +2
      Abort
  un_silent:

  ; 卸载前同样关闭运行中的进程（含 sidecar/python），避免 RMDir 失败留下残留
  Call un.CloseInstalledProcesses
  StrCmp $0 0 uninst_close_ok
    !insertmacro ES_LOG_LINE UWARN "uninstall WARNING processes still in use method=$ES_CLOSE_METHOD"
    MessageBox MB_ICONEXCLAMATION|MB_OK "仍有 English Shadow 进程占用安装目录，部分程序文件可能需要重启后才能删除。$\r$\n您的项目资料库、模型与设置不会被删除。"
  uninst_close_ok:

  Delete "$DESKTOP\${APPNAME}.lnk"
  Delete "$SMPROGRAMS\${APPNAME}\${APPNAME}.lnk"
  Delete "$SMPROGRAMS\${APPNAME}\卸载 ${APPNAME}.lnk"
  RMDir "$SMPROGRAMS\${APPNAME}"

  DeleteRegKey HKCU "${UNINSTKEY}"
  DeleteRegKey HKCU "${REGROOT}"

  ; 只删除程序目录，保留 %LOCALAPPDATA%\EnglishShadow 下的用户资料库、模型与设置
  Delete "$INSTDIR\Uninstall.exe"
  RMDir /r "$INSTDIR"
  DetailPrint "卸载完成（用户资料库与模型已保留）"
  !insertmacro ES_LOG_LINE UDONE "uninstall done dir=$INSTDIR userDataPreserved"
SectionEnd
