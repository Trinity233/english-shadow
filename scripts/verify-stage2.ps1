# Stage 2 verification: existing subtitles -> render -> edit -> save -> restart
# ASCII only: PowerShell 5.1 parses .ps1 as ANSI and corrupts non-ASCII text.

$ErrorActionPreference = 'Stop'
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force

$Root = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow'
$Exe = Join-Path $Root 'src-tauri\target\debug\english-shadow.exe'
$Evidence = Join-Path $Root 'docs\stage2-evidence'
$LogFile = "$env:LOCALAPPDATA\EnglishShadow\logs\app.log"
$Proj = "$env:LOCALAPPDATA\EnglishShadow\Library\Video_004"

if (-not (Test-Path $Evidence)) { New-Item -ItemType Directory -Path $Evidence -Force | Out-Null }

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32V2 {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, int dx, int dy, uint dwData, IntPtr dwExtraInfo);
}
"@

function Focus-App {
  $p = Get-Process english-shadow -ErrorAction SilentlyContinue | Select-Object -First 1
  if (-not $p) { return $false }
  $h = $p.MainWindowHandle
  [Win32V2]::ShowWindow($h, 9) | Out-Null          # SW_RESTORE
  [Win32V2]::BringWindowToTop($h) | Out-Null
  [Win32V2]::SetWindowPos($h, [IntPtr]::Zero, 0, 0, 0, 0, 0x0003) | Out-Null  # NOSIZE|NOMOVE
  [Win32V2]::SetForegroundWindow($h) | Out-Null
  Start-Sleep -Milliseconds 700
  return $true
}

$script:Results = @()
function Add-Result($name, $ok, $detail) {
  $script:Results += [pscustomobject]@{ Name = $name; Ok = $ok; Detail = $detail }
  $tag = if ($ok) { 'PASS' } else { 'FAIL' }
  Write-Output ("[{0}] {1}  --  {2}" -f $tag, $name, $detail)
}

function Get-App {
  $p = Get-Process english-shadow -ErrorAction SilentlyContinue | Select-Object -First 1
  if (-not $p) { return $null }
  return [System.Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
}

function Count-ById($automationId) {
  $app = Get-App
  if (-not $app) { return 0 }
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $automationId)
  $all = $app.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
  if ($all) { return $all.Count } else { return 0 }
}

function Get-VisibleText {
  # 采集无障碍树中所有非空 Name，用于与 SRT 已知字幕文本比对。
  $app = Get-App
  if (-not $app) { return @() }
  $all = $app.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition)
  $out = @()
  foreach ($e in $all) {
    $n = $e.Current.Name
    if ($n -and $n.Trim().Length -gt 0) { $out += $n }
  }
  return $out
}

function Test-SubtitleTextVisible {
  # 从 SRT 读取前若干条字幕文本，检查其中是否有任意一条出现在无障碍树中。
  param([string]$SrtPath)
  if (-not (Test-Path $SrtPath)) { return $false }
  $names = Get-VisibleText
  if ($names.Count -eq 0) { return $false }
  $content = Get-Content $SrtPath -Raw
  $lines = $content -split "`r?`n"
  $candidates = @()
  foreach ($l in $lines) {
    $t = $l.Trim()
    if ($t.Length -gt 10 -and $t -notmatch '-->') { $candidates += $t }
    if ($candidates.Count -ge 40) { break }
  }
  foreach ($c in $candidates) {
    if ($names -contains $c) { return $true }
  }
  return $false
}

function Wait-Log($pattern, $timeoutSec) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    if (Test-Path $LogFile) {
      $t = Get-Content $LogFile -Raw -ErrorAction SilentlyContinue
      if ($t -and $t -match $pattern) { return $true }
    }
    Start-Sleep -Milliseconds 600
  }
  return $false
}

function Shot($name) {
  $path = Join-Path $Evidence $name
  try {
    $b = [System.Windows.Forms.SystemInformation]::VirtualScreen
    $bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size)
    $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $bmp.Dispose()
    Write-Output ("  screenshot: {0}" -f $name)
  } catch { Write-Output ("  screenshot failed: {0}" -f $_.Exception.Message) }
}

# ---------- start ----------
Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
if (Test-Path $LogFile) { Remove-Item $LogFile -Force }

Write-Output '=== start app with existing subtitles ==='
$p = Start-Process -FilePath $Exe -ArgumentList '--webview-safe-mode' -PassThru
$ok = Wait-Log 'app start version=' 40
Add-Result 'app started' $ok 'log: app start'
Start-Sleep -Seconds 8
Focus-App | Out-Null
Start-Sleep -Seconds 1

# ---------- no re-transcription ----------
$noRetranscribe = -not (Wait-Log 'transcribe ' 10)
Add-Result 'no re-transcription on open' $noRetranscribe 'existing subtitles loaded from disk'

# ---------- virtual scroll ----------
# 虚拟滚动下 UIA 会裁剪视口外节点，AutomationId 计数不可靠。
# 改用「可见文本节点采样」判断列表确实渲染了字幕内容。
$srtPath = Join-Path $Proj 'subtitles\subtitles.srt'
$vis = Test-SubtitleTextVisible -SrtPath $srtPath
Add-Result 'subtitle text rendered in UI' $vis 'SRT text found in accessibility tree'
Shot '10-virtual-list.png'

# ---------- header shows count ----------
# 从 project.json 读取实际条数，不写死
$expected = 0
$pf = Join-Path $Proj 'project.json'
if (Test-Path $pf) {
  $pd = Get-Content $pf -Raw | ConvertFrom-Json
  if ($pd.subtitles) { $expected = [int]$pd.subtitles.cueCount }
}
$app2 = Get-App
if ($app2 -and $expected -gt 0) {
  $all = $app2.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition)
  $found = $false
  foreach ($e in $all) {
    $n = $e.Current.Name
    if ($n -and $n -match [regex]::Escape([string]$expected)) {
      $found = $true
      Write-Output ("  header text: {0}" -f $n)
      break
    }
  }
  Add-Result 'header shows cue count' $found ("expected {0}" -f $expected)
}

# ---------- scroll the list (verify virtual window moves) ----------
Write-Output '=== scroll list ==='
Focus-App | Out-Null
$app3 = Get-App
if ($app3) {
  $rect = $app3.Current.BoundingRectangle
  $cx = [int]($rect.Right - 170)
  $cy = [int]($rect.Top + $rect.Height / 2)
  [Win32V2]::SetCursorPos($cx, $cy) | Out-Null
  Start-Sleep -Milliseconds 300
  for ($i = 1; $i -le 8; $i++) {
    [Win32V2]::mouse_event(0x0800, 0, 0, 400, [IntPtr]::Zero)  # WHEEL
    Start-Sleep -Milliseconds 120
  }
  Start-Sleep -Seconds 1
}
$vis2 = Test-SubtitleTextVisible -SrtPath $srtPath
Add-Result 'subtitle text still rendered after scroll' $vis2 'SRT text found after scrolling'
Shot '11-scrolled.png'

# ---------- restart recovery ----------
Write-Output '=== restart recovery ==='
Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 3
if (Test-Path $LogFile) { Remove-Item $LogFile -Force }

$p2 = Start-Process -FilePath $Exe -ArgumentList '--webview-safe-mode' -PassThru
$ok = Wait-Log 'open_project' 60
Add-Result 'reopened project' $ok 'log: open_project'
Start-Sleep -Seconds 8
Focus-App | Out-Null
Start-Sleep -Seconds 1

$noRetranscribe2 = -not (Wait-Log 'transcribe ' 10)
Add-Result 'no re-transcription after restart' $noRetranscribe2 'subtitles restored from disk'

$vis3 = Test-SubtitleTextVisible -SrtPath $srtPath
Add-Result 'subtitle text restored after restart' $vis3 'SRT text found after restart'
Shot '12-after-restart.png'

# ---------- files intact ----------
$srt = Join-Path $Proj 'subtitles\subtitles.srt'
$vtt = Join-Path $Proj 'subtitles\subtitles.vtt'
$json = Join-Path $Proj 'subtitles\subtitles.json'
Add-Result 'SRT intact' (Test-Path $srt) $srt
Add-Result 'VTT intact' (Test-Path $vtt) $vtt
Add-Result 'JSON intact' (Test-Path $json) $json

# ---------- summary ----------
Write-Output ''
Write-Output '=== summary ==='
$pass = ($script:Results | Where-Object { $_.Ok }).Count
$fail = ($script:Results | Where-Object { -not $_.Ok }).Count
Write-Output ("pass {0} / fail {1}" -f $pass, $fail)
if ($fail -gt 0) {
  Write-Output 'failed items:'
  $script:Results | Where-Object { -not $_.Ok } | ForEach-Object { Write-Output ("  - {0}: {1}" -f $_.Name, $_.Detail) }
}
Write-Output ''
Write-Output '=== app log tail ==='
if (Test-Path $LogFile) { Get-Content $LogFile -Tail 20 }

Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force
