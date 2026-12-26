# Stage 1 end-to-end check.
# ASCII-only content on purpose: PowerShell 5.1 reads .ps1 as ANSI otherwise.
# Drives the real built executable with UI Automation + keyboard, captures
# screenshots and compares the application log as evidence.

$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32 {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
}
"@

$root    = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow'
$exe     = Join-Path $root 'src-tauri\target\debug\english-shadow.exe'
$media   = Join-Path $root 'test-media'
$shots   = Join-Path $root 'docs\stage1-evidence'
$appData = Join-Path $env:LOCALAPPDATA 'EnglishShadow'
$logFile = Join-Path $appData 'logs\app.log'
$layoutFile = Join-Path $appData 'layout.json'

New-Item -ItemType Directory -Force -Path $shots | Out-Null

$results = New-Object System.Collections.ArrayList
function Add-Result($name, $ok, $detail) {
  [void]$results.Add([pscustomobject]@{ Case = $name; Pass = [bool]$ok; Detail = $detail })
  $tag = if ($ok) { 'PASS' } else { 'FAIL' }
  Write-Host ("[{0}] {1} :: {2}" -f $tag, $name, $detail)
}

function Shot($name) {
  $path = Join-Path $shots $name
  $bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
  $bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
  $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
  $g.Dispose(); $bmp.Dispose()
  Write-Host ("screenshot -> {0}" -f $name)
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
  [Win32]::ShowWindow($proc.MainWindowHandle, 9) | Out-Null
  [Win32]::SetForegroundWindow($proc.MainWindowHandle) | Out-Null
  Start-Sleep -Milliseconds 400
  return $true
}

function Send-Keys($keys) {
  Focus-App | Out-Null
  [System.Windows.Forms.SendKeys]::SendWait($keys)
  Start-Sleep -Milliseconds 350
}

function Get-AppElement {
  $proc = Get-AppProcess
  if (-not $proc -or $proc.MainWindowHandle -eq 0) { return $null }
  return [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
}

function Find-ById($automationId, $timeoutSec = 10) {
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

function Invoke-ById($automationId, $timeoutSec = 10) {
  $el = Find-ById $automationId $timeoutSec
  if (-not $el) { return $false }
  $pattern = $null
  if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
    $pattern.Invoke()
    return $true
  }
  return $false
}

function Read-Label($prefix) {
  $app = Get-AppElement
  if (-not $app) { return $null }
  $all = $app.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition)
  foreach ($e in $all) {
    $n = $e.Current.Name
    if ($n -and $n.StartsWith($prefix)) { return $n }
  }
  return $null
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

# ---------- 0. clean test state ----------
Get-Process -Name 'english-shadow' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 1
foreach ($p in @((Join-Path $appData 'Library'), (Join-Path $appData 'settings.json'), $layoutFile)) {
  if (Test-Path $p) { Remove-Item $p -Recurse -Force }
}
if (Test-Path $logFile) { Remove-Item $logFile -Force }
Write-Host 'clean state ready'

$videoA = Join-Path $media 'test_a_720p_20s.mp4'
$videoB = Join-Path $media 'test_b_1080p_35s.mp4'
$sizeA  = (Get-Item $videoA).Length

# ---------- 1. launch with CLI import ----------
$proc = Start-Process -FilePath $exe -ArgumentList @('--webview-safe-mode', '--import', $videoA) -PassThru
Start-Sleep -Seconds 4
$win = Get-AppProcess
Add-Result 'app window created' ($null -ne $win) ("pid=$($proc.Id) title=$($win.MainWindowTitle)")
Add-Result 'import via CLI' (Wait-Log 'import_video ok' 45) 'log: import_video ok'
Add-Result 'project opened after import' (Wait-Log 'open_project' 20) 'log: open_project'
Add-Result 'video metadata loaded' (Wait-Log 'video loaded duration=20\.00' 30) 'log: video loaded duration=20.00'
Add-Result 'builtin theme validated' (-not ((LogText) -match '\[ERROR\].*default-')) 'no theme validation error in log'
Add-Result 'original file untouched' ((Get-Item $videoA).Length -eq $sizeA) ("size=$sizeA")
$copied = Join-Path $appData 'Library\Video_001\source\original_video.mp4'
Add-Result 'video copied into project' (Test-Path $copied) $copied
Shot '01-imported-and-loaded.png'

# ---------- 2. play / pause ----------
Send-Keys ' '
Add-Result 'space starts playback' (Wait-Log '\[ui\] play' 12) 'log: [ui] play'
Start-Sleep -Seconds 2
Shot '02-playing.png'
Send-Keys ' '
Add-Result 'space pauses playback' (Wait-Log '\[ui\] pause' 12) 'log: [ui] pause'
Shot '03-paused.png'

# ---------- 3. seek by arrow key ----------
$before = Read-Label 'current-time'
Send-Keys '{RIGHT}'
Start-Sleep -Milliseconds 900
$after = Read-Label 'current-time'
Add-Result 'right arrow seeks forward' ($before -and $after -and ($before -ne $after)) ("before=$before after=$after")

# ---------- 4. true window fullscreen ----------
Send-Keys 'f'
Add-Result 'F enters window fullscreen' (Wait-Log 'fullscreen=true' 12) 'log: fullscreen=true'
Start-Sleep -Milliseconds 800
Shot '04-fullscreen.png'
Send-Keys '{ESC}'
Add-Result 'Esc exits fullscreen' (Wait-Log 'fullscreen=false' 12) 'log: fullscreen=false'

# ---------- 5. import second video through the real file dialog ----------
function Find-InDialog($dlg, $automationId) {
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $automationId)
  return $dlg.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
}

if (Invoke-ById 'es-btn-import' 12) {
  $dlg = Wait-Dialog 20
  if ($dlg) {
    $ok = $false
    $edit = Find-InDialog $dlg '1001'
    $openBtn = Find-InDialog $dlg '1'
    if ($edit -and $openBtn) {
      $vp = $null
      if ($edit.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
        $vp.SetValue($videoB)
        Start-Sleep -Milliseconds 500
      }
      $ip = $null
      if ($openBtn.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$ip)) {
        $ip.Invoke()
      }
      $ok = Wait-Log 'import_video ok project=.*folder=Video_002' 60
      Add-Result 'import via file dialog' $ok 'log: import_video ok folder=Video_002 (UIA value+invoke)'
    } else {
      Add-Result 'import via file dialog' $false 'filename edit (1001) or open button (1) not found'
    }
    Add-Result 'second video loaded' (Wait-Log 'video loaded duration=35\.00' 30) 'log: video loaded duration=35.00'
    if (-not $ok) {
      $cancel = Find-InDialog $dlg '2'
      if ($cancel) {
        $cp = $null
        if ($cancel.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$cp)) {
          $cp.Invoke()
        }
      }
      Start-Sleep -Seconds 1
    }
  } else {
    Add-Result 'import via file dialog' $false 'file dialog window not found'
  }
} else {
  Add-Result 'import via file dialog' $false 'import button not found by AutomationId es-btn-import'
}
Start-Sleep -Seconds 1
Shot '05-second-project.png'

# ---------- 6. switch project by clicking the tree item ----------
if (Invoke-ById 'es-tree-item-Video_001' 12) {
  Start-Sleep -Seconds 2
  $ok = Wait-Log 'open_project .*name=Video_001' 20
  Add-Result 'switch to first project' $ok 'log: open_project name=Video_001'
} else {
  Add-Result 'switch to first project' $false 'tree item not found by AutomationId'
}
Shot '06-switched-project.png'

# ---------- 7. collapse left pane and check layout persistence ----------
if (Invoke-ById 'es-toggle-left' 10) {
  Start-Sleep -Seconds 1
  $layout = if (Test-Path $layoutFile) { Get-Content $layoutFile -Raw } else { '' }
  Add-Result 'layout persisted after collapse' ($layout -match 'leftCollapsed') ("layout.json=$($layout -replace '\s','')")
  Shot '07-left-collapsed.png'
  Invoke-ById 'es-toggle-left' 10 | Out-Null
  Start-Sleep -Milliseconds 800
} else {
  Add-Result 'layout persisted after collapse' $false 'splitter toggle not found by AutomationId'
}

# ---------- 8. restart and verify restore ----------
Get-Process -Name 'english-shadow' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
$proc2 = Start-Process -FilePath $exe -ArgumentList @('--webview-safe-mode') -PassThru
Start-Sleep -Seconds 5
$win2 = Get-AppProcess
Add-Result 'restart restores window' ($null -ne $win2) ("pid=$($proc2.Id)")
Add-Result 'restart restores last project' (Wait-Log 'open_project' 25) 'log: open_project after restart'
Shot '08-restarted.png'

# ---------- summary ----------
Write-Host ''
Write-Host '================ SUMMARY ================'
$pass = 0; $fail = 0
foreach ($r in $results) {
  if ($r.Pass) { $pass++ } else { $fail++ }
  Write-Host ("{0,-6} {1}" -f $(if ($r.Pass) { 'PASS' } else { 'FAIL' }), $r.Case)
}
Write-Host ("passed={0} failed={1}" -f $pass, $fail)
Write-Host ''
Write-Host '---------------- LOG (last 40 lines) ----------------'
if (Test-Path $logFile) { Get-Content $logFile -Tail 40 }
