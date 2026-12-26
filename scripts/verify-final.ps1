# Final verification after follow-up fixes:
#  1) new import flow (probe source -> copy -> size check)
#  2) collapse buttons reachable
#  3) fullscreen really hides left/right panels (checked via accessibility tree)
# ASCII-only content on purpose.

$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32e {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
}
"@

$root    = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow'
$exe     = Join-Path $root 'src-tauri\target\debug\english-shadow.exe'
$shots   = Join-Path $root 'docs\stage1-evidence'
$appData = Join-Path $env:LOCALAPPDATA 'EnglishShadow'
$logFile = Join-Path $appData 'logs\app.log'
$videoA  = Join-Path $root 'test-media\test_a_720p_20s.mp4'

New-Item -ItemType Directory -Force -Path $shots | Out-Null

$results = New-Object System.Collections.ArrayList
function Add-Result($name, $ok, $detail) {
  [void]$results.Add([pscustomobject]@{ Case = $name; Pass = [bool]$ok; Detail = $detail })
  $tag = if ($ok) { 'PASS' } else { 'FAIL' }
  Write-Host ("[{0}] {1} :: {2}" -f $tag, $name, $detail)
}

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

function Focus-App {
  $proc = Get-AppProcess
  if (-not $proc) { return $false }
  [Win32e]::ShowWindow($proc.MainWindowHandle, 9) | Out-Null
  [Win32e]::SetForegroundWindow($proc.MainWindowHandle) | Out-Null
  Start-Sleep -Milliseconds 500
  return $true
}

function Shot($name) {
  Focus-App | Out-Null
  $path = Join-Path $shots $name
  $bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
  $bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
  $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
  $g.Dispose(); $bmp.Dispose()
  Write-Host ("screenshot -> {0}" -f $name)
}

function Get-AppElement {
  $proc = Get-AppProcess
  if (-not $proc -or $proc.MainWindowHandle -eq 0) { return $null }
  return [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
}

function Exists-ById($automationId, $timeoutSec = 5) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    $app = Get-AppElement
    if ($app) {
      $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $automationId)
      $el = $app.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
      if ($el) { return $true }
    }
    Start-Sleep -Milliseconds 300
  }
  return $false
}

# ---------- 1. new import flow ----------
Get-Process -Name 'english-shadow' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
if (Test-Path $logFile) { Remove-Item $logFile -Force }
$proc = Start-Process -FilePath $exe -ArgumentList ('--webview-safe-mode --import "' + $videoA + '"') -PassThru
Start-Sleep -Seconds 5
Add-Result 'new import flow (probe source, copy, size check)' (Wait-Log 'import_video ok' 60) 'log: import_video ok'
Add-Result 'project opened after import' (Wait-Log 'open_project' 20) 'log: open_project'

# ---------- 2. collapse buttons ----------
Add-Result 'left collapse button reachable' (Exists-ById 'es-toggle-left' 10) 'AutomationId es-toggle-left'
Add-Result 'right collapse button reachable' (Exists-ById 'es-toggle-right' 10) 'AutomationId es-toggle-right'
Shot '23-normal-layout.png'

# ---------- 3. fullscreen hides side panels ----------
Focus-App | Out-Null
[System.Windows.Forms.SendKeys]::SendWait('f')
$fs = Wait-Log 'fullscreen=true' 15
Add-Result 'F enters fullscreen' $fs 'log: fullscreen=true'
Start-Sleep -Milliseconds 1200
$leftHidden = -not (Exists-ById 'es-btn-import' 5)
$rightHidden = -not (Exists-ById 'es-toggle-right' 5)
Add-Result 'left panel hidden in fullscreen' $leftHidden 'es-btn-import not in accessibility tree'
Add-Result 'right panel hidden in fullscreen' $rightHidden 'es-toggle-right not in accessibility tree'
[System.Windows.Forms.SendKeys]::SendWait('{ESC}')
$exit = Wait-Log 'fullscreen=false' 15
Add-Result 'Esc exits fullscreen' $exit 'log: fullscreen=false'
Start-Sleep -Milliseconds 1000
Add-Result 'panels restored after fullscreen' (Exists-ById 'es-btn-import' 10) 'es-btn-import back in tree'

Write-Host ''
Write-Host '================ SUMMARY (FINAL) ================'
$pass = 0; $fail = 0
foreach ($r in $results) {
  if ($r.Pass) { $pass++ } else { $fail++ }
  Write-Host ("{0,-6} {1}" -f $(if ($r.Pass) { 'PASS' } else { 'FAIL' }), $r.Case)
}
Write-Host ("passed={0} failed={1}" -f $pass, $fail)
Write-Host ''
Write-Host '---------------- LOG (last 15 lines) ----------------'
if (Test-Path $logFile) { Get-Content $logFile -Tail 15 }
Write-Host ''
Write-Host '---------------- LIBRARY ----------------'
$lib = Join-Path $appData 'Library'
if (Test-Path $lib) { Get-ChildItem $lib | Select-Object -ExpandProperty Name }
