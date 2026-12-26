# Stage 1 supplementary e2e: project switching + splitter drag + collapse + restart restore.
# ASCII-only content on purpose (PowerShell 5.1 reads .ps1 as ANSI otherwise).
# The file-dialog import path is NOT covered here; see stage1 report.

$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32b {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, int dx, int dy, uint dwData, IntPtr dwExtraInfo);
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
  [Win32b]::ShowWindow($proc.MainWindowHandle, 9) | Out-Null
  [Win32b]::SetForegroundWindow($proc.MainWindowHandle) | Out-Null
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

function LogText { if (Test-Path $logFile) { Get-Content $logFile -Raw } else { '' } }

function Wait-Log($pattern, $timeoutSec) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    if ((LogText) -match $pattern) { return $true }
    Start-Sleep -Milliseconds 300
  }
  return $false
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

function Drag-ById($automationId, $dx) {
  $el = Find-ById $automationId 12
  if (-not $el) { return $false }
  Focus-App | Out-Null
  $rect = $el.Current.BoundingRectangle
  $x = [int]($rect.Left + $rect.Width / 2)
  # start near the top edge: the collapse button sits on top of the handle centre
  $y = [int]($rect.Top + 4)
  [Win32b]::SetCursorPos($x, $y) | Out-Null
  Start-Sleep -Milliseconds 250
  [Win32b]::mouse_event(0x0002, 0, 0, 0, [IntPtr]::Zero)   # LEFTDOWN
  Start-Sleep -Milliseconds 200
  for ($i = 1; $i -le 10; $i++) {
    [Win32b]::SetCursorPos($x + [int]($dx * $i / 10), $y) | Out-Null
    Start-Sleep -Milliseconds 60
  }
  [Win32b]::mouse_event(0x0004, 0, 0, 0, [IntPtr]::Zero)   # LEFTUP
  Start-Sleep -Milliseconds 800
  return $true
}

function Read-Layout {
  if (Test-Path $layoutFile) { return (Get-Content $layoutFile -Raw) }
  return ''
}

# ---------- 1. launch and import the second video via CLI ----------
Get-Process -Name 'english-shadow' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
if (Test-Path $logFile) { Remove-Item $logFile -Force }
if (Test-Path $layoutFile) { Remove-Item $layoutFile -Force }

$videoB = Join-Path $media 'test_b_1080p_35s.mp4'
$proc = Start-Process -FilePath $exe -ArgumentList @('--webview-safe-mode', '--import', $videoB) -PassThru
Start-Sleep -Seconds 4
Add-Result 'second project created' (Wait-Log 'import_video ok project=.*folder=Video_0\d\d' 45) 'log: import_video ok folder=Video_0xx'
Add-Result 'second video loaded' (Wait-Log 'video loaded duration=35\.00' 30) 'log: video loaded duration=35.00'
Shot '10-two-projects.png'

# ---------- 2. switch project by clicking the tree item ----------
if (Invoke-ById 'es-tree-item-Video_001' 15) {
  Start-Sleep -Seconds 2
  $ok = Wait-Log 'open_project .*name=Video_001' 20
  Add-Result 'switch to first project' $ok 'log: open_project name=Video_001'
} else {
  Add-Result 'switch to first project' $false 'tree item es-tree-item-Video_001 not found'
}
Shot '11-switched-to-video001.png'

# ---------- 3. drag the left splitter to resize ----------
if (Drag-ById 'es-toggle-left-handle' 90) {
  $layout = Read-Layout
  $m = [regex]::Match($layout, '"leftWidth":\s*(\d+)')
  $width = if ($m.Success) { [int]$m.Groups[1].Value } else { 0 }
  Add-Result 'drag resizes left panel' ($width -gt 260) ("leftWidth=$width (default 260)")
  Shot '12-left-resized.png'
} else {
  Add-Result 'drag resizes left panel' $false 'splitter handle not found'
}

# ---------- 4. collapse / expand left pane -> layout persisted ----------
if (Invoke-ById 'es-toggle-left' 12) {
  Start-Sleep -Seconds 1
  $layout = Read-Layout
  Add-Result 'layout persisted after collapse' ($layout -match '"leftCollapsed":\s*true') ("layout.json=$($layout -replace '\s','')")
  Shot '13-left-collapsed.png'
  if (Invoke-ById 'es-toggle-left' 12) {
    Start-Sleep -Seconds 1
    $layout2 = Read-Layout
    Add-Result 'layout persisted after expand' ($layout2 -match '"leftCollapsed":\s*false') ("layout.json=$($layout2 -replace '\s','')")
  } else {
    Add-Result 'layout persisted after expand' $false 'toggle not found on second click'
  }
} else {
  Add-Result 'layout persisted after collapse' $false 'splitter toggle es-toggle-left not found'
}

# ---------- 5. restart and verify restore ----------
Get-Process -Name 'english-shadow' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
$proc2 = Start-Process -FilePath $exe -ArgumentList @('--webview-safe-mode') -PassThru
Start-Sleep -Seconds 5
Add-Result 'restart restores last project' (Wait-Log 'open_project' 25) 'log: open_project after restart'
$layout3 = Read-Layout
$m3 = [regex]::Match($layout3, '"leftWidth":\s*(\d+)')
$width3 = if ($m3.Success) { [int]$m3.Groups[1].Value } else { 0 }
Add-Result 'layout restored after restart' ($width3 -gt 260) ("leftWidth=$width3 after restart")
Shot '14-restarted.png'

Write-Host ''
Write-Host '================ SUMMARY (B) ================'
$pass = 0; $fail = 0
foreach ($r in $results) {
  if ($r.Pass) { $pass++ } else { $fail++ }
  Write-Host ("{0,-6} {1}" -f $(if ($r.Pass) { 'PASS' } else { 'FAIL' }), $r.Case)
}
Write-Host ("passed={0} failed={1}" -f $pass, $fail)
Write-Host ''
Write-Host '---------------- LOG (last 20 lines) ----------------'
if (Test-Path $logFile) { Get-Content $logFile -Tail 20 }
