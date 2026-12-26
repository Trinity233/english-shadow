# Verify the file-dialog import path end to end with a real file.
# ASCII-only content on purpose.

$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32d {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
}
"@

$root    = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow'
$exe     = Join-Path $root 'src-tauri\target\debug\english-shadow.exe'
$appData = Join-Path $env:LOCALAPPDATA 'EnglishShadow'
$logFile = Join-Path $appData 'logs\app.log'
$target  = '<USERPROFILE>\Downloads\风骚律师 0101.mp4'

function LogText { if (Test-Path $logFile) { Get-Content $logFile -Raw } else { '' } }

function Wait-Log($pattern, $timeoutSec) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    if ((LogText) -match $pattern) { return $true }
    Start-Sleep -Milliseconds 300
  }
  return $false
}

function Get-AppProcess {
  $proc = Get-Process -Name 'english-shadow' -ErrorAction SilentlyContinue | Select-Object -First 1
  if (-not $proc) { return $null }
  $deadline = (Get-Date).AddSeconds(30)
  while ((Get-Date) -lt $deadline) {
    if ($proc.MainWindowHandle -ne 0) { return $proc }
    Start-Sleep -Milliseconds 300
    $proc.Refresh()
  }
  return $proc
}

function Get-AppElement {
  $proc = Get-AppProcess
  if (-not $proc -or $proc.MainWindowHandle -eq 0) { return $null }
  return [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
}

function Find-ById($automationId, $timeoutSec = 12) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    $app = Get-AppElement
    if ($app) {
      $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $automationId)
      $el = $app.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
      if ($el) { return $el }
    }
    Start-Sleep -Milliseconds 400
  }
  return $null
}

function Invoke-ById($automationId, $timeoutSec = 12) {
  $el = Find-ById $automationId $timeoutSec
  if (-not $el) { return $false }
  $pattern = $null
  if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
    $pattern.Invoke()
    return $true
  }
  return $false
}

function Wait-Dialog($timeoutSec = 20) {
  $app = Get-AppProcess
  if (-not $app) { return $null }
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    $rootEl = [System.Windows.Automation.AutomationElement]::RootElement
    $cond = New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $app.Id)
    $wins = $rootEl.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
    foreach ($w in $wins) {
      if ($w.Current.ClassName -eq '#32770') { return $w }
    }
    Start-Sleep -Milliseconds 400
  }
  return $null
}

function Find-InDialog($dlg, $automationId) {
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $automationId)
  return $dlg.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
}

# ---------- ensure the app is running ----------
Get-Process -Name 'english-shadow' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
if (Test-Path $logFile) { Remove-Item $logFile -Force }
$proc = Start-Process -FilePath $exe -ArgumentList '--webview-safe-mode' -PassThru
Start-Sleep -Seconds 5
$win = Get-AppProcess
if (-not $win) { Write-Host '[FAIL] app did not start'; exit 1 }
Write-Host ("app started pid={0}" -f $win.Id)

# ---------- click import, fill the dialog, confirm ----------
if (-not (Invoke-ById 'es-btn-import' 15)) { Write-Host '[FAIL] import button not found'; exit 1 }
$opened = Wait-Log 'pick_video_file: dialog opened' 20
Write-Host ("[{0}] dialog opened" -f $(if ($opened) { 'PASS' } else { 'FAIL' }))

$dlg = Wait-Dialog 20
if (-not $dlg) { Write-Host '[FAIL] dialog window not found'; exit 1 }

$edit = Find-InDialog $dlg '1001'
$openBtn = Find-InDialog $dlg '1'
if ($edit -and $openBtn) {
  $vp = $null
  if ($edit.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
    $vp.SetValue($target)
    Start-Sleep -Milliseconds 600
  }
  $ip = $null
  if ($openBtn.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$ip)) {
    $ip.Invoke()
  }
  Write-Host '[info] filename set and open button invoked'
} else {
  Write-Host '[FAIL] filename edit (1001) or open button (1) not found'
}

$selected = Wait-Log 'pick_video_file: selected' 20
Write-Host ("[{0}] dialog returned a path" -f $(if ($selected) { 'PASS' } else { 'FAIL' }))

$ok = Wait-Log 'import_video ok' 300
Write-Host ("[{0}] import_video ok" -f $(if ($ok) { 'PASS' } else { 'FAIL' }))

Write-Host ''
Write-Host '---------------- LOG (last 15 lines) ----------------'
if (Test-Path $logFile) { Get-Content $logFile -Tail 15 }
Write-Host ''
Write-Host '---------------- LIBRARY ----------------'
$lib = Join-Path $appData 'Library'
if (Test-Path $lib) { Get-ChildItem $lib | Select-Object -ExpandProperty Name }
