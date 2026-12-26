# Verify stage 1 follow-up fixes:
#  1) file dialog uses the non-blocking API (opens + cancels without hanging)
#  2) collapse buttons are always visible
#  3) fullscreen covers left/right panels and the timeline
# ASCII-only content on purpose.

$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32c {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
}
"@

$root    = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow'
$shots   = Join-Path $root 'docs\stage1-evidence'
$appData = Join-Path $env:LOCALAPPDATA 'EnglishShadow'
$logFile = Join-Path $appData 'logs\app.log'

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
  [Win32c]::ShowWindow($proc.MainWindowHandle, 9) | Out-Null
  [Win32c]::SetForegroundWindow($proc.MainWindowHandle) | Out-Null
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

# ---------- 1. collapse buttons present and visible ----------
$leftToggle = Find-ById 'es-toggle-left' 12
$rightToggle = Find-ById 'es-toggle-right' 12
Add-Result 'left collapse button reachable' ($null -ne $leftToggle) 'AutomationId es-toggle-left'
Add-Result 'right collapse button reachable' ($null -ne $rightToggle) 'AutomationId es-toggle-right'
Shot '20-collapse-buttons.png'

# ---------- 2. file dialog: open then cancel (non-blocking API) ----------
if (Invoke-ById 'es-btn-import' 12) {
  $opened = Wait-Log 'pick_video_file: dialog opened' 20
  Add-Result 'dialog opened (async API)' $opened 'log: pick_video_file: dialog opened'
  $dlg = Wait-Dialog 20
  if ($dlg) {
    $cancel = Find-InDialog $dlg '2'
    if ($cancel) {
      $cp = $null
      if ($cancel.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$cp)) {
        $cp.Invoke()
      }
    } else {
      $h = [IntPtr]$dlg.Current.NativeWindowHandle
      [Win32c]::SetForegroundWindow($h) | Out-Null
      Start-Sleep -Milliseconds 400
      [System.Windows.Forms.SendKeys]::SendWait('{ESC}')
    }
    $cancelled = Wait-Log 'pick_video_file: cancelled' 20
    Add-Result 'dialog cancel returns to app' $cancelled 'log: pick_video_file: cancelled'
  } else {
    Add-Result 'dialog cancel returns to app' $false 'dialog window not found'
  }
} else {
  Add-Result 'dialog opened (async API)' $false 'import button not found'
}

# ---------- 3. fullscreen covers side panels and timeline ----------
Focus-App | Out-Null
[System.Windows.Forms.SendKeys]::SendWait('f')
$fs = Wait-Log 'fullscreen=true' 15
Add-Result 'F enters fullscreen' $fs 'log: fullscreen=true'
Start-Sleep -Milliseconds 1200
Shot '21-fullscreen-covers-panels.png'
[System.Windows.Forms.SendKeys]::SendWait('{ESC}')
$exit = Wait-Log 'fullscreen=false' 15
Add-Result 'Esc exits fullscreen' $exit 'log: fullscreen=false'
Start-Sleep -Milliseconds 800
Shot '22-after-fullscreen.png'

Write-Host ''
Write-Host '================ SUMMARY (FIXES) ================'
$pass = 0; $fail = 0
foreach ($r in $results) {
  if ($r.Pass) { $pass++ } else { $fail++ }
  Write-Host ("{0,-6} {1}" -f $(if ($r.Pass) { 'PASS' } else { 'FAIL' }), $r.Case)
}
Write-Host ("passed={0} failed={1}" -f $pass, $fail)
Write-Host ''
Write-Host '---------------- LOG (last 20 lines) ----------------'
if (Test-Path $logFile) { Get-Content $logFile -Tail 20 }
