# Stage 3 end-to-end test on real user video Video_004.
# Pure ASCII only (PowerShell 5.1 parses .ps1 as ANSI).
# Never writes project.json directly (prevents BOM corruption); all state changes go through app UI / IPC.

$ErrorActionPreference = 'Continue'
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force

$Root = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow'
$Exe = Join-Path $Root 'src-tauri\target\debug\english-shadow.exe'
$Evidence = Join-Path $Root 'docs\stage3-evidence'
$AudioEv = Join-Path $Evidence 'audio'
$LogFile = Join-Path $env:LOCALAPPDATA 'EnglishShadow\logs\app.log'
$LibRoot = Join-Path $env:LOCALAPPDATA 'EnglishShadow\Library'
$Proj = Join-Path $LibRoot 'Video_004'
$AppDataDir = Join-Path $env:LOCALAPPDATA 'EnglishShadow'
$SettingsFile = Join-Path $AppDataDir 'settings.json'
$LayoutFile = Join-Path $AppDataDir 'layout.json'
$Ffmpeg = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\.toolchain\ffmpeg\ffmpeg.exe'

foreach ($d in @($Evidence, $AudioEv)) {
  if (-not (Test-Path $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
}

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32S3 {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, IntPtr lpdwProcessId);
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, UIntPtr dwExtraInfo);
  [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
  [DllImport("user32.dll")] public static extern uint MapVirtualKey(uint uCode, uint uMapType);
  [DllImport("imm32.dll")] public static extern IntPtr ImmGetDefaultIMEWnd(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr hWnd, uint msg, IntPtr wp, IntPtr lp);
}
"@

$script:Results = @()
function Add-Result($name, $ok, $detail) {
  $script:Results += [pscustomobject]@{ Name = $name; Ok = [bool]$ok; Detail = "$detail" }
  $tag = 'FAIL'
  if ($ok) { $tag = 'PASS' }
  Write-Output ("[{0}] {1}  --  {2}" -f $tag, $name, $detail)
}

function Read-LogText {
  if (-not (Test-Path $LogFile)) { return '' }
  return (Get-Content $LogFile -Raw -Encoding UTF8 -ErrorAction SilentlyContinue)
}

function Get-MatchCount($pattern) {
  $t = Read-LogText
  if (-not $t) { return 0 }
  return [regex]::Matches($t, $pattern, [System.Text.RegularExpressions.RegexOptions]::Multiline).Count
}

function Wait-CountIncrease($pattern, $before, $timeoutSec) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    $c = Get-MatchCount $pattern
    if ($c -gt $before) { return $true }
    Start-Sleep -Milliseconds 600
  }
  return $false
}

function Get-LastMatchLine($pattern) {
  $t = Read-LogText
  if (-not $t) { return '' }
  $m = [regex]::Matches($t, $pattern, [System.Text.RegularExpressions.RegexOptions]::Multiline)
  if ($m.Count -eq 0) { return '' }
  return $m[$m.Count - 1].Value
}

function Get-App {
  $p = Get-Process english-shadow -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if (-not $p) { return $null }
  return [System.Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
}

function Focus-App {
  $p = Get-Process english-shadow -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if ($p) {
    $h = $p.MainWindowHandle
    if ([Win32S3]::IsIconic($h)) { [Win32S3]::ShowWindow($h, 9) | Out-Null }
    $curTid = [Win32S3]::GetCurrentThreadId()
    $tgtTid = [Win32S3]::GetWindowThreadProcessId($h, [IntPtr]::Zero)
    [Win32S3]::AttachThreadInput($curTid, $tgtTid, $true) | Out-Null
    [Win32S3]::SetForegroundWindow($h) | Out-Null
    [Win32S3]::BringWindowToTop($h) | Out-Null
    [Win32S3]::AttachThreadInput($curTid, $tgtTid, $false) | Out-Null
  }
  Start-Sleep -Milliseconds 300
}

function Find-ById($automationId, $timeoutSec) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    $app = Get-App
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

function Invoke-ById($automationId, $timeoutSec) {
  $el = Find-ById $automationId $timeoutSec
  if (-not $el) { return $false }
  try {
    $pat = $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
    $pat.Invoke()
    return $true
  } catch {
    try {
      $el.SetFocus()
      [System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
      return $true
    } catch { return $false }
  }
}

function Get-NameById($automationId) {
  $el = Find-ById $automationId 5
  if (-not $el) { return '' }
  return $el.Current.Name
}

function Read-ProjectJson {
  $f = Join-Path $Proj 'project.json'
  return (Get-Content $f -Raw -Encoding UTF8 | ConvertFrom-Json)
}

function Sha256($path) {
  if (-not (Test-Path $path)) { return '' }
  return (Get-FileHash -Path $path -Algorithm SHA256).Hash
}

function Set-RangeInputs($startStr, $endStr, $expectedStart, $expectedEnd) {
  Focus-App
  $before = Get-MatchCount 'separate range set'
  $expectedPat = "separate range set start=$expectedStart(\.0+)? end=$expectedEnd(\.0+)?"

  $elS = Find-ById 'es-sep-start' 10
  $elE = Find-ById 'es-sep-end' 10
  if (-not $elS -or -not $elE) { return $false }

  # Focus start via UIA, set Value, then set end, then blur by focusing neutral button -> onBlur normalizes both
  try { $elS.SetFocus() } catch {}
  $vpS = $elS.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
  $vpS.SetValue($startStr)
  try { $elE.SetFocus() } catch {}
  $vpE = $elE.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
  $vpE.SetValue($endStr)
  $other = Find-ById 'es-btn-view-range' 5
  if (-not $other) { $other = Find-ById 'es-btn-separate' 5 }
  if ($other) { try { $other.SetFocus() } catch {} }

  # Verify both store range (formatted drafts) and commit (either via setRange log or draft normalization)
  $sExpectedFmt = '{0:00}:{1:00.0}' -f [math]::Floor([double]$expectedStart / 60), ([double]$expectedStart % 60)
  $eExpectedFmt = '{0:00}:{1:00.0}' -f [math]::Floor([double]$expectedEnd / 60), ([double]$expectedEnd % 60)
  $deadline = (Get-Date).AddSeconds(6)
  while ((Get-Date) -lt $deadline) {
    $curS = (Find-ById 'es-sep-start' 2).GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
    $curE = (Find-ById 'es-sep-end' 2).GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
    if ($curS -eq $sExpectedFmt -and $curE -eq $eExpectedFmt) { return $true }
    # Also accept committed log + preset duration check
    if ($curS -eq $startStr -and $curE -eq $endStr -and (Get-MatchCount $expectedPat) -gt $before) { return $true }
    Start-Sleep -Milliseconds 400
  }
  # Fallback: UIA SetFocus on input and type ASCII value with Ctrl+A (proven working in this environment)
  $elS2 = Find-ById 'es-sep-start' 5
  $elE2 = Find-ById 'es-sep-end' 5
  $elS2.SetFocus()
  [System.Windows.Forms.SendKeys]::SendWait('^a')
  [System.Windows.Forms.SendKeys]::SendWait($startStr)
  $elE2.SetFocus()
  [System.Windows.Forms.SendKeys]::SendWait('^a')
  [System.Windows.Forms.SendKeys]::SendWait($endStr)
  $other = Find-ById 'es-btn-view-range' 5
  if ($other) { try { $other.SetFocus() } catch {} }
  Start-Sleep -Seconds 1
  $curS = (Find-ById 'es-sep-start' 2).GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
  $curE = (Find-ById 'es-sep-end' 2).GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
  Write-Output ("  Set-RangeInputs final values: start=" + $curS + " end=" + $curE + " expectedFmt=" + $sExpectedFmt + "/" + $eExpectedFmt)
  return ($curS -eq $sExpectedFmt -and $curE -eq $eExpectedFmt)
}

function Get-Telemetry($mode, $beforeCount, $timeoutSec) {
  $pat = "(?m)^.*audioengine .* mode=$mode videoMuted=.*$"
  if (-not (Wait-CountIncrease $pat $beforeCount $timeoutSec)) { return $null }
  Start-Sleep -Milliseconds 300
  $line = Get-LastMatchLine $pat
  if (-not $line) { return $null }
  $g = {
    param($p)
    $m = [regex]::Match($line, $p)
    if ($m.Success) { return $m.Groups[1].Value }
    return ''
  }
  return [pscustomobject]@{
    raw = $line
    videoMuted = (& $g 'videoMuted=(true|false)')
    bgPaused = (& $g 'bgPaused=(true|false)')
    bgVol = [double](& $g 'bgVol=([0-9.]+)')
    bgAdv = [double](& $g 'bgAdv=(-?[0-9.]+)')
    voicePaused = (& $g 'voicePaused=(true|false)')
    voiceVol = [double](& $g 'voiceVol=([0-9.]+)')
    voiceAdv = [double](& $g 'voiceAdv=(-?[0-9.]+)')
    videoAdv = [double](& $g 'videoAdv=([0-9.]+)')
  }
}

function Send-MouseClick($x, $y) {
  [Win32S3]::SetCursorPos($x, $y) | Out-Null
  Start-Sleep -Milliseconds 100
  [Win32S3]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 50
  [Win32S3]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
}

function Click-MouseOnly($el) {
  if (-not $el) { return $false }
  $r = $el.Current.BoundingRectangle
  [Win32S3]::SetCursorPos([int]($r.Left + $r.Width / 2), [int]($r.Top + $r.Height / 2)) | Out-Null
  Start-Sleep -Milliseconds 120
  [Win32S3]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 60
  [Win32S3]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 300
  return $true
}

function Send-VkKey($vk) {
  $scan = [byte]0x1F
  if ($vk -ne 0x53) { $scan = [byte]([Win32S3]::MapVirtualKey($vk, 0) -band 0xFF) }
  [Win32S3]::keybd_event([byte]$vk, $scan, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 60
  [Win32S3]::keybd_event([byte]$vk, $scan, 2, [UIntPtr]::Zero)
}

function Set-ImeEnglishMode() {
  $p = Get-Process english-shadow -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if (-not $p) { return }
  $imeW = [Win32S3]::ImmGetDefaultIMEWnd($p.MainWindowHandle)
  if ($imeW -ne [IntPtr]::Zero) {
    # WM_IME_CONTROL (0x0283), IMC_SETCONVERSIONMODE (0x0002), value 0 = alphanumeric (English)
    [Win32S3]::SendMessage($imeW, 0x0283, [IntPtr]2, [IntPtr]0) | Out-Null
  }
}

function Click-ElementPhysically($el) {
  if (-not $el) { return $false }
  try {
    Focus-App
    $app = Get-App
    # Warm-up click on title bar (activates window first; Windows otherwise eats first click on non-foreground window)
    $ar = $app.Current.BoundingRectangle
    Send-MouseClick ([int]($ar.Left + 240)) ([int]($ar.Top + 14))
    Start-Sleep -Milliseconds 250
    # Re-read target rect after window activation
    $r = $el.Current.BoundingRectangle
    Send-MouseClick ([int]($r.Left + $r.Width / 2)) ([int]($r.Top + $r.Height / 2))
    Start-Sleep -Milliseconds 250
    return $true
  } catch { return $false }
}

function Shot($name) {
  $path = Join-Path $Evidence $name
  try {
    Focus-App
    $b = [System.Windows.Forms.SystemInformation]::VirtualScreen
    $bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size)
    $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $bmp.Dispose()
    Write-Output ("  screenshot: {0}" -f $name)
  } catch { Write-Output ("  screenshot failed: {0}" -f $_.Exception.Message) }
}

function Get-WorkerProcessCount {
  $list = Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains('separation_worker.py') }
  if ($null -eq $list) { return 0 }
  return @($list).Count
}

function Close-AppGracefully {
  $procs = Get-Process english-shadow -ErrorAction SilentlyContinue
  foreach ($p in $procs) { $null = $p.CloseMainWindow() }
  $deadline = (Get-Date).AddSeconds(10)
  while ((Get-Date) -lt $deadline) {
    $still = Get-Process english-shadow -ErrorAction SilentlyContinue
    if (-not $still) { break }
    Start-Sleep -Milliseconds 500
  }
  Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
  Start-Sleep -Seconds 2
}

function Select-ComboItemByUia($comboId, $nameContains, $itemIndex) {
  $el = Find-ById $comboId 10
  if (-not $el) { return $false }
  try {
    $ecp = $el.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
    $ecp.Expand()
    Start-Sleep -Milliseconds 500
    $app = Get-App
    $cond = New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
      [System.Windows.Automation.ControlType]::ListItem)
    # Search descendants of combo first; fallback to app root (popup may be hosted at root)
    $items = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    if (-not $items -or $items.Count -eq 0) {
      $items = $app.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    }
    $target = $null
    if ($nameContains -ne '') {
      for ($i = 0; $i -lt $items.Count; $i++) {
        if ($items[$i].Current.Name -and $items[$i].Current.Name.Contains($nameContains)) { $target = $items[$i]; break }
      }
    } elseif ($itemIndex -ge 0 -and $itemIndex -lt $items.Count) {
      $target = $items[$itemIndex]
    }
    if ($target) {
      try {
        $sip = $target.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
        $sip.Select()
      } catch {
        $ip = $target.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $ip.Invoke()
      }
      Start-Sleep -Milliseconds 600
      try { if ($ecp.Current.ExpandCollapseState -eq 1) { $ecp.Collapse() } } catch {}
      return $true
    }
    try { $ecp.Collapse() } catch {}
    return $false
  } catch { return $false }
}

function Select-ComboIndexByKey($comboId, $keySeq) {
  $el = Find-ById $comboId 10
  if (-not $el) { return $false }
  Focus-App
  try { $el.SetFocus() } catch {}
  Start-Sleep -Milliseconds 200
  [System.Windows.Forms.SendKeys]::SendWait($keySeq)
  Start-Sleep -Milliseconds 500
  return $true
}

# =========================================================================
# 0. Baseline snapshot & hashes
# =========================================================================
Write-Output '=== 0. baseline ==='
Close-AppGracefully
if (Test-Path $LogFile) { Remove-Item $LogFile -Force -ErrorAction SilentlyContinue }

$origVideoHashBefore = Sha256 (Join-Path $Proj 'source\original_video.mp4')
$srtHashBefore = Sha256 (Join-Path $Proj 'subtitles\subtitles.srt')
$vttHashBefore = Sha256 (Join-Path $Proj 'subtitles\subtitles.vtt')
$subJsonHashBefore = Sha256 (Join-Path $Proj 'subtitles\subtitles.json')
Copy-Item (Join-Path $Proj 'project.json') (Join-Path $Evidence 'project-before-stage3.json') -Force

$sepRoot = Join-Path $Proj 'audio\separations'
$preSepDirs = @()
if (Test-Path $sepRoot) {
  $preSepDirs = @(Get-ChildItem $sepRoot -Directory -Filter 'sep_*' | Select-Object -ExpandProperty Name)
}
Write-Output ("  pre-existing sep dirs: {0}; workers before: {1}" -f $preSepDirs.Count, (Get-WorkerProcessCount))

# =========================================================================
# 1. Start & open Video_004
# =========================================================================
Write-Output '=== 1. start app ==='
Start-Process -FilePath $Exe -ArgumentList '--webview-safe-mode' | Out-Null
$ok = Wait-CountIncrease 'app start version=' 0 40
Add-Result 'App started' $ok 'log: app start'
$ok = Wait-CountIncrease 'open_project|load_project' 0 40
Start-Sleep -Seconds 8
Add-Result 'Last project auto-opened on startup' $ok 'log: open_project / load_project'
Focus-App

# Ensure Video_004 is the active project
$pj0 = Read-ProjectJson
$isV4 = $false
if (Test-Path (Join-Path $Proj 'project.json')) {
  # check via UI button presence or load_project log
  $lp = Get-LastMatchLine 'load_project prj_[a-z0-9]+'
  $targetPid = $pj0.projectId
  if ($lp.Contains($targetPid)) { $isV4 = $true }
}
Add-Result 'Opened Video_004 project' $isV4 (Get-LastMatchLine 'load_project prj_[a-z0-9]+')

$sepPanelFound = [bool](Find-ById 'es-sep-panel' 20)
Add-Result 'Separation panel rendered' $sepPanelFound 'AutomationId es-sep-panel'

$modelReady = $false
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline) {
  $mn = Get-NameById 'es-sep-model-state'
  $ms = Get-Content $SettingsFile -Raw -Encoding UTF8
  if ($mn -match 'BandIt') { $modelReady = $true; break }
  # BandIt text only appears when downloaded (Chinese status for not-downloaded is shorter)
  Start-Sleep -Milliseconds 800
}
# More robust check via Python sidecar model file SHA verified already: check log or local onnx file size
$onnxPath = Join-Path $AppDataDir 'models\bandit-v2\bandit_v2_speech.onnx'
$modelFileOk = (Test-Path $onnxPath) -and ((Get-Item $onnxPath).Length -eq 80780627)
Add-Result 'Separation model present in app cache' $modelFileOk ("path=$onnxPath sizeOk=$modelFileOk")
Shot '01-initial-ready.png'

# =========================================================================
# 2. Extract original 48k stereo mix & expand timeline & mixed waveform
# =========================================================================
Write-Output '=== 2. extract original mix ==='
$mixBefore = Get-MatchCount 'original_mix'
Invoke-ById 'es-btn-extract-audio' 10 | Out-Null
$ok = Wait-CountIncrease 'original_mix' $mixBefore 90
Add-Result 'Original 48k stereo WAV extracted or reused' $ok (Get-LastMatchLine 'original_mix')

$mixWav = Join-Path $Proj 'audio\original_mix.wav'
$mixInfoOk = $false
if (Test-Path $mixWav) {
  $sz = (Get-Item $mixWav).Length
  $mixInfoOk = ($sz -gt 500000000)
}
Add-Result 'Original mix WAV size matches full-length audio (>500MB)' $mixInfoOk ("size=$((Get-Item $mixWav -ErrorAction SilentlyContinue).Length)")
$mixHashAfterExtract = Sha256 $mixWav

# Expand timeline via user button so all waveforms fit in viewport
$layoutBefore = Get-Content $LayoutFile -Raw -Encoding UTF8 | ConvertFrom-Json
$heightBefore = $layoutBefore.timelineHeight
if ($heightBefore -lt 330) {
  Invoke-ById 'es-btn-toggle-timeline-size' 10 | Out-Null
  Start-Sleep -Seconds 2
}
$layoutAfter = Get-Content $LayoutFile -Raw -Encoding UTF8 | ConvertFrom-Json
Add-Result 'Timeline expanded via user button & persisted' ($layoutAfter.timelineHeight -ge 330) ("height {0} -> {1}" -f $heightBefore, $layoutAfter.timelineHeight)

# Ensure mixed reference lane is visible so es-wave-mix is rendered
$cbMix = Find-ById 'es-show-mixed-ref' 10
if ($cbMix) {
  try {
    $tp = $cbMix.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
    if ($tp.Current.ToggleState -eq 0) { $tp.Toggle() }
  } catch {}
}
Start-Sleep -Seconds 2
$mixWaveOk = $false
$deadline = (Get-Date).AddSeconds(60)
while ((Get-Date) -lt $deadline) {
  $n = Get-NameById 'es-wave-mix'
  if ($n -match 'peaksReady=true peakAbs=([0-9.]+)') {
    if ([double]$Matches[1] -gt 0.01) { $mixWaveOk = $true; break }
  }
  Start-Sleep -Milliseconds 800
}
Add-Result 'Mixed track real waveform rendered from extracted WAV' $mixWaveOk (Get-NameById 'es-wave-mix')
Shot '02-mix-waveform.png'
$cbMix2 = Find-ById 'es-show-mixed-ref' 5
if ($cbMix2) {
  try {
    $tp2 = $cbMix2.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
    if ($tp2.Current.ToggleState -eq 1) { $tp2.Toggle() }
  } catch {}
}
Start-Sleep -Seconds 1

# =========================================================================
# 3. Set range 316 ~ 328 via UI & run S key separation
# =========================================================================
Write-Output '=== 3. set range & S key ==='
$rangeSetOk = Set-RangeInputs '316' '328' '316' '328'
Add-Result 'Range inputs 316~328 applied & committed' $rangeSetOk (Get-LastMatchLine 'separate range set')
Shot '03-range-configured.png'

$sKeyTriggered = $false
$focusIdBeforeS = ''
$reqBeforeS = Get-MatchCount 'separate .+project='
$viaAttempt = 0

# Attempt 1: physical clicks + IME alphanumeric mode + keybd_event
$btnViewRange = Find-ById 'es-btn-view-range' 10
if ($btnViewRange) {
  $elS = Find-ById 'es-sep-start' 5
  if ($elS) { Click-MouseOnly $elS | Out-Null }
  Set-ImeEnglishMode
  Click-MouseOnly $btnViewRange | Out-Null
  Set-ImeEnglishMode
  $fo = [System.Windows.Automation.AutomationElement]::FocusedElement
  if ($fo) { $focusIdBeforeS = $fo.Current.AutomationId }
  if ($focusIdBeforeS -eq 'es-btn-view-range') {
    [Win32S3]::keybd_event(0x53, 0x1F, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 60
    [Win32S3]::keybd_event(0x53, 0x1F, 2, [UIntPtr]::Zero)
  }
}
if (Wait-CountIncrease 'separate .+project=' $reqBeforeS 5) { $sKeyTriggered = $true; $viaAttempt = 1 }

# Attempt 2 (if needed): physical click on main play/pause button for native renderer focus + SendKeys 's'
if (-not $sKeyTriggered) {
  $btnPlay = Find-ById 'es-btn-play' 5
  if ($btnPlay) { Click-MouseOnly $btnPlay | Out-Null }
  Set-ImeEnglishMode
  [System.Windows.Forms.SendKeys]::SendWait('s')
  if (Wait-CountIncrease 'separate .+project=' $reqBeforeS 5) { $sKeyTriggered = $true; $viaAttempt = 2 }
  # pause playback if attempt 2 clicked play and S didn't start task (keep clean state)
  $sp = [System.Windows.Automation.AutomationElement]::FromHandle((Get-Process english-shadow | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1).MainWindowHandle)
}
$diagLines = @()
Get-Content $LogFile -Encoding UTF8 -ErrorAction SilentlyContinue | Select-String -Pattern 'shortcut keydown' | Select-Object -Last 3 | ForEach-Object { $diagLines += $_.Line }
Write-Output ("  S attempts detail: focusBeforeS=$focusIdBeforeS viaAttempt=$viaAttempt diag=" + ($diagLines -join ' || '))
Add-Result 'S keyboard shortcut triggers separation' $sKeyTriggered ("viaAttempt=$viaAttempt focusBeforeS=$focusIdBeforeS diag=" + ($diagLines -join ' || '))

if (-not $sKeyTriggered) {
  Invoke-ById 'es-btn-separate' 10 | Out-Null
}

# Progress screenshot mid-run
Start-Sleep -Seconds 10
$progName = Get-NameById 'es-sep-progress-text'
if (-not $progName) { $progName = Get-NameById 'es-sep-running' }
Shot '04-separating-progress.png'
Add-Result 'Real progress UI visible during separation' ([bool](Find-ById 'es-sep-running' 1)) ("text=" + $progName)

# Wait for separation completion
$doneBefore = 0
$ok = Wait-CountIncrease 'separate .*sep_id=sep_[a-z0-9]+ range=' $doneBefore 360
Add-Result 'AI separation completed on real video' $ok (Get-LastMatchLine 'separate .*sep_id=sep_[a-z0-9]+ range=')
Start-Sleep -Seconds 5
Shot '05-separation-done-waveforms.png'

$pj1 = Read-ProjectJson
Add-Result 'project.json separation status done & provider recorded' ($pj1.separation.status -eq 'done') ("status=$($pj1.separation.status) provider=$($pj1.separation.provider)")
$isDml = ($pj1.separation.provider -eq 'DmlExecutionProvider')
Add-Result 'Default DirectML provider used (AMD 780M)' $isDml ("provider=$($pj1.separation.provider)")
Add-Result 'Source audio metadata recorded in project.json' ($pj1.source.audio.relPath -eq 'audio/original_mix.wav') ("audio.relPath=$($pj1.source.audio.relPath)")

$bgTrack = @($pj1.tracks | Where-Object { $_.kind -eq 'background' })[0]
$voiceTrack = @($pj1.tracks | Where-Object { $_.kind -eq 'originalVoice' })[0]
$mixedTracks = @($pj1.tracks | Where-Object { $_.kind -eq 'mixed' })
$trackStructOk = ($pj1.tracks.Count -eq 2 -and $null -ne $bgTrack -and $null -ne $voiceTrack -and $mixedTracks.Count -eq 0)
Add-Result 'Tracks replaced with Background + Original Voice (6.4)' $trackStructOk ("count=$($pj1.tracks.Count) kinds=$((@($pj1.tracks | ForEach-Object { $_.kind })) -join ',')")
Add-Result 'Background track locked=true, Original Voice locked=false' ($bgTrack.locked -eq $true -and $voiceTrack.locked -eq $false) ("bg.locked=$($bgTrack.locked) voice.locked=$($voiceTrack.locked)")

$run1BgRel = $bgTrack.relPath
$run1VoiceRel = $voiceTrack.relPath
$run1BgFile = Join-Path $Proj $run1BgRel
$run1VoiceFile = Join-Path $Proj $run1VoiceRel
Add-Result 'Separated stems saved as independent WAV files' ((Test-Path $run1BgFile) -and (Test-Path $run1VoiceFile)) ("bg=$((Get-Item $run1BgFile).Length)B voice=$((Get-Item $run1VoiceFile).Length)B")

$run1BgHash = Sha256 $run1BgFile
$run1VoiceHash = Sha256 $run1VoiceFile

# Original assets protection checks
Add-Result 'Original video file SHA256 unchanged' ((Sha256 (Join-Path $Proj 'source\original_video.mp4')) -eq $origVideoHashBefore) 'source/original_video.mp4 hash identical'
Add-Result 'Subtitles SRT/VTT/JSON SHA256 unchanged (Stage 2 regression)' ((Sha256 (Join-Path $Proj 'subtitles\subtitles.srt')) -eq $srtHashBefore -and (Sha256 (Join-Path $Proj 'subtitles\subtitles.vtt')) -eq $vttHashBefore -and (Sha256 (Join-Path $Proj 'subtitles\subtitles.json')) -eq $subJsonHashBefore) 'subtitle files byte-identical'
Add-Result 'Original mixed WAV not overwritten by separation' ((Sha256 $mixWav) -eq $mixHashAfterExtract) 'audio/original_mix.wav hash identical before/after separation'

# Waveform checks via aria-label ASCII fields
$bgWaveName = Get-NameById 'es-wave-bg'
$voiceWaveName = Get-NameById 'es-wave-voice'
$bgPeak = 0.0; $voicePeak = 0.0
if ($bgWaveName -match 'peaksReady=true peakAbs=([0-9.]+)') { $bgPeak = [double]$Matches[1] }
if ($voiceWaveName -match 'peaksReady=true peakAbs=([0-9.]+)') { $voicePeak = [double]$Matches[1] }
Add-Result 'Background & Original Voice real waveforms rendered' ($bgPeak -gt 0.01 -and $voicePeak -gt 0.01) ("bg=$bgWaveName | voice=$voiceWaveName")
Add-Result 'No waveform kind whitelist rejection errors' ((Get-MatchCount 'kind=originalVoice') -eq 0) ("kindErrCount=" + (Get-MatchCount 'kind=originalVoice'))
Shot '05-focused-waveforms.png'
Invoke-ById 'es-btn-view-full' 5 | Out-Null
Start-Sleep -Seconds 2
Shot '05b-full-timeline-view.png'
Invoke-ById 'es-btn-view-range' 5 | Out-Null
Start-Sleep -Seconds 1
Add-Result 'Voice and background waveforms reflect different signals' ([math]::Abs($bgPeak - $voicePeak) -gt 0.005) ("diffPeak=$([math]::Abs($bgPeak - $voicePeak))")

# =========================================================================
# 4. Audition 4 modes (objective telemetry of real audio playback)
# =========================================================================
Write-Output '=== 4. audition modes ==='
$stemErrPat = 'audioengine stem .*code='

$cBg = Get-MatchCount "(?m)^.*audioengine .* mode=background videoMuted=.*$"
Invoke-ById 'es-listen-background' 10 | Out-Null
Invoke-ById 'es-listen-restart' 5 | Out-Null
$tBg = Get-Telemetry 'background' $cBg 25
if ($null -eq $tBg) {
  Add-Result 'Audition Background-only: telemetry received' $false 'no telemetry line'
} else {
  $okBg = ($tBg.videoMuted -eq 'true' -and $tBg.bgPaused -eq 'false' -and $tBg.voicePaused -eq 'true' -and $tBg.bgVol -gt 0 -and $tBg.voiceVol -eq 0 -and $tBg.bgAdv -gt 1.4)
  Add-Result 'Audition Background-only: only background audio plays & advances' $okBg $tBg.raw
}
Shot '06-audition-background.png'

$cVo = Get-MatchCount "(?m)^.*audioengine .* mode=voice videoMuted=.*$"
Invoke-ById 'es-listen-voice' 10 | Out-Null
Invoke-ById 'es-listen-restart' 5 | Out-Null
$tVo = Get-Telemetry 'voice' $cVo 25
if ($null -eq $tVo) {
  Add-Result 'Audition Voice-only: telemetry received' $false 'no telemetry line'
} else {
  $okVo = ($tVo.videoMuted -eq 'true' -and $tVo.bgPaused -eq 'true' -and $tVo.voicePaused -eq 'false' -and $tVo.bgVol -eq 0 -and $tVo.voiceVol -gt 0 -and $tVo.voiceAdv -gt 1.4)
  Add-Result 'Audition Voice-only: only original voice plays & advances' $okVo $tVo.raw
}
Shot '07-audition-voice.png'

$cSt = Get-MatchCount "(?m)^.*audioengine .* mode=stems videoMuted=.*$"
Invoke-ById 'es-listen-stems' 10 | Out-Null
Invoke-ById 'es-listen-restart' 5 | Out-Null
$tSt = Get-Telemetry 'stems' $cSt 25
if ($null -eq $tSt) {
  Add-Result 'Audition Stems mix: telemetry received' $false 'no telemetry line'
} else {
  $okSt = ($tSt.videoMuted -eq 'true' -and $tSt.bgPaused -eq 'false' -and $tSt.voicePaused -eq 'false' -and $tSt.bgVol -gt 0 -and $tSt.voiceVol -gt 0 -and $tSt.bgAdv -gt 1.2 -and $tSt.voiceAdv -gt 1.2)
  Add-Result 'Audition Background+Voice: both stems play simultaneously' $okSt $tSt.raw
}
Shot '08-audition-stems.png'

$cOr = Get-MatchCount "(?m)^.*audioengine .* mode=original videoMuted=.*$"
Invoke-ById 'es-listen-original' 10 | Out-Null
Invoke-ById 'es-listen-restart' 5 | Out-Null
$tOr = Get-Telemetry 'original' $cOr 25
if ($null -eq $tOr) {
  Add-Result 'Audition Original mix: telemetry received' $false 'no telemetry line'
} else {
  $okOr = ($tOr.videoMuted -eq 'false' -and $tOr.bgPaused -eq 'true' -and $tOr.voicePaused -eq 'true' -and $tOr.videoAdv -gt 1.4)
  Add-Result 'Audition Original mix: native video audio plays & stems silent' $okOr $tOr.raw
}
Shot '09-audition-original.png'

Add-Result 'No stem audio load errors reported by engine' ((Get-MatchCount $stemErrPat) -eq 0) ("stemErrCount=" + (Get-MatchCount $stemErrPat))

# Auto-stop at range end test (12s range from start via track label click)
$stopBefore = Get-MatchCount 'audioengine .*mode=voice t=[0-9.]+ stopAt='
Invoke-ById 'es-track-label-voice' 10 | Out-Null
$autoStopped = Wait-CountIncrease 'audioengine .*mode=voice t=[0-9.]+ stopAt=' $stopBefore 30
$stopLine = Get-LastMatchLine 'audioengine .*mode=voice t=[0-9.]+ stopAt=.*'
$stopT = -1.0
if ($stopLine -match 't=([0-9.]+)') { $stopT = [double]$Matches[1] }
Start-Sleep -Seconds 1
$pauseLabel = [string]([char]0x64AD) + [char]0x653E  # Chinese label for "Play" (paused state)
$playBtnName = Get-NameById 'es-btn-play'
Add-Result 'Auto-pauses at range end during audition playback' ($autoStopped -and $stopT -ge 326.5 -and $stopT -le 329.0 -and $playBtnName -eq $pauseLabel) ("stopT=$stopT btnName=$playBtnName")

# =========================================================================
# 5. Non-overwrite second version & version switch
# =========================================================================
Write-Output '=== 5. non-overwrite & version switch ==='
$sepDoneBefore = Get-MatchCount 'separate .*sep_id=sep_[a-z0-9]+ range='
$range2Ok = Set-RangeInputs '317' '323' '317' '323'
Add-Result 'Range changed to 317~323 for second version' $range2Ok (Get-LastMatchLine 'separate range set')
Invoke-ById 'es-btn-separate' 10 | Out-Null
$ok2 = Wait-CountIncrease 'separate .*sep_id=sep_[a-z0-9]+ range=' $sepDoneBefore 240
Add-Result 'Second separation version completed (session cache reuse)' $ok2 (Get-LastMatchLine 'separate .*sep_id=sep_[a-z0-9]+ range=')
Start-Sleep -Seconds 3

$pj2 = Read-ProjectJson
$run2BgRel = $pj2.separation.background.relPath
$run2BgFile = Join-Path $Proj $run2BgRel
$run2SepId = Split-Path (Split-Path $run2BgRel -Parent) -Leaf
$histIds = @($pj2.separation.history | ForEach-Object { $_.sepId })
$run1SepId = Split-Path (Split-Path $run1BgRel -Parent) -Leaf

Add-Result 'Second run uses new directory (non-overwrite)' ($run2BgRel -ne $run1BgRel -and (Test-Path $run2BgFile)) ("run1=$run1BgRel run2=$run2BgRel")
Add-Result 'Previous version recorded in history metadata' ($histIds -contains $run1SepId) ("history=[$($histIds -join ',')]")
Add-Result 'Previous run1 files SHA256 untouched by new run' ((Sha256 $run1BgFile) -eq $run1BgHash -and (Sha256 $run1VoiceFile) -eq $run1VoiceHash) 'run1 stems byte-identical'
Add-Result 'Original mix WAV still unchanged after multiple runs' ((Sha256 $mixWav) -eq $mixHashAfterExtract) 'original_mix.wav unchanged'
Shot '10-second-version.png'

# Switch back to run1 via version select UIA SelectionItemPattern (suffix = last 6 of sepId)
$run1Suffix = $run1SepId.Substring($run1SepId.Length - 6)
$vsSelOk = Select-ComboItemByUia 'es-sep-version' $run1Suffix -1
Start-Sleep -Seconds 1
$swOk = $false
$deadline = (Get-Date).AddSeconds(12)
while ((Get-Date) -lt $deadline) {
  $pjt = Read-ProjectJson
  if ($pjt.separation.background.relPath -eq $run1BgRel) { $swOk = $true; break }
  Start-Sleep -Milliseconds 600
}
$pjAfterSwitch = Read-ProjectJson
Add-Result 'Switch back to run1 version via selector works' $swOk ("active=$($pjAfterSwitch.separation.background.relPath)")
Add-Result 'Switched-out run2 preserved in history (non-destructive)' (@($pjAfterSwitch.separation.history | ForEach-Object { $_.sepId }) -contains $run2SepId) 'run2 still in history'

# =========================================================================
# 6. Cancel in-progress separation: protect original & previous versions
# =========================================================================
Write-Output '=== 6. cancel protection ==='
$cancelRangeOk = Set-RangeInputs '300' '340' '300' '340'
$sepStartCancelBefore = Get-MatchCount 'separate .*start=300 end=340'
Invoke-ById 'es-btn-separate' 10 | Out-Null
$startedCancelJob = Wait-CountIncrease 'separate .*start=300 end=340' $sepStartCancelBefore 20
Start-Sleep -Seconds 8
$cancelBtnFound = [bool](Find-ById 'es-btn-cancel-separate' 8)
Invoke-ById 'es-btn-cancel-separate' 5 | Out-Null

$cancelStateOk = $false
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline) {
  $pc = Read-ProjectJson
  if ($pc.aiState.separationTask.status -eq 'cancelled') { $cancelStateOk = $true; break }
  Start-Sleep -Milliseconds 800
}
$pjc = Read-ProjectJson
$tmpDirs = @()
if (Test-Path $sepRoot) { $tmpDirs = @(Get-ChildItem $sepRoot -Directory -Filter '*.tmp') }
Add-Result 'Cancel button cancels running separation task' ($cancelRangeOk -and $startedCancelJob -and $cancelBtnFound -and $cancelStateOk) ("rangeOk=$cancelRangeOk reqLogged=$startedCancelJob btnFound=$cancelBtnFound stateOk=$cancelStateOk status=$($pjc.aiState.separationTask.status)")
Add-Result 'After cancel previous done separation remains active' ($pjc.separation.status -eq 'done' -and $pjc.separation.background.relPath -eq $run1BgRel) ("status=$($pjc.separation.status) active=$($pjc.separation.background.relPath)")
Add-Result 'Cancel leaves no .tmp staging directories & keeps old files' ($tmpDirs.Count -eq 0 -and (Sha256 $run1BgFile) -eq $run1BgHash -and (Sha256 $run1VoiceFile) -eq $run1VoiceHash -and (Sha256 $mixWav) -eq $mixHashAfterExtract) ("tmpCount=$($tmpDirs.Count)")
Shot '11-after-cancel.png'

# =========================================================================
# 7. Volume control & background lock enforcement
# =========================================================================
Write-Output '=== 7. gain & lock ==='
$gainEl = Find-ById 'es-gain-bg' 10
$gainSetOk = $false
if ($gainEl) {
  try {
    $rp = $gainEl.GetCurrentPattern([System.Windows.Automation.RangeValuePattern]::Pattern)
    $rp.SetValue(-8.0)
    $gainSetOk = $true
  } catch {
    Focus-App
    try { $gainEl.SetFocus() } catch {}
    [System.Windows.Forms.SendKeys]::SendWait('{HOME}')
    for ($i = 0; $i -lt 52; $i++) { [System.Windows.Forms.SendKeys]::SendWait('{RIGHT}') }
    $gainSetOk = $true
  }
  # Trigger blur -> immediate flush
  $nextBtn = Find-ById 'es-btn-separate' 5
  if ($nextBtn) { try { $nextBtn.SetFocus() } catch {} }
  Start-Sleep -Seconds 1
}

$gainPersisted = $false
$deadline = (Get-Date).AddSeconds(10)
while ((Get-Date) -lt $deadline) {
  $pg = Read-ProjectJson
  $bt = @($pg.tracks | Where-Object { $_.kind -eq 'background' })[0]
  if ([math]::Abs([double]$bt.gainDb - (-8.0)) -lt 0.1) { $gainPersisted = $true; break }
  Start-Sleep -Milliseconds 600
}
$pg2 = Read-ProjectJson
$bt2 = @($pg2.tracks | Where-Object { $_.kind -eq 'background' })[0]
Add-Result 'Background gain slider persists gainDb to project.json' ($gainSetOk -and $gainPersisted) ("gainDb=$($bt2.gainDb)")
Add-Result 'Background track remains locked after gain & cancel' ($bt2.locked -eq $true) ("locked=$($bt2.locked)")

# Verify gain is applied to live playback volume (gainDb -8 -> volume ~0.398)
$cBgG = Get-MatchCount "(?m)^.*audioengine .* mode=background videoMuted=.*$"
Invoke-ById 'es-listen-background' 10 | Out-Null
$tBgGain = Get-Telemetry 'background' $cBgG 25
$volApplied = $false
if ($null -ne $tBgGain) { $volApplied = ($tBgGain.bgVol -gt 0.3 -and $tBgGain.bgVol -lt 0.5 -and $tBgGain.bgAdv -gt 1.4) }
Add-Result 'Adjusted background gain actually changes audible playback volume' $volApplied ($tBgGain.raw)

# =========================================================================
# 8. CPU provider separation via UI
# =========================================================================
Write-Output '=== 8. CPU mode separation ==='
Select-ComboItemByUia 'es-sep-provider' '' 2 | Out-Null
$cpuSelOk = $false
$deadline = (Get-Date).AddSeconds(8)
while ((Get-Date) -lt $deadline) {
  $sjson = Get-Content $SettingsFile -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($sjson.audioSeparation.provider -eq 'cpu') { $cpuSelOk = $true; break }
  Start-Sleep -Milliseconds 500
}
Add-Result 'Provider selector switches to pure CPU mode' $cpuSelOk 'settings.json audioSeparation.provider=cpu'

Set-RangeInputs '317' '320' '317' '320' | Out-Null
$cpuDoneBefore = Get-MatchCount 'separate .*sep_id=sep_[a-z0-9]+ range='
Invoke-ById 'es-btn-separate' 10 | Out-Null
$cpuDoneOk = Wait-CountIncrease 'separate .*sep_id=sep_[a-z0-9]+ range=' $cpuDoneBefore 180
$pjCpu = Read-ProjectJson
Add-Result 'Pure CPU mode separation completes on real video' ($cpuDoneOk -and $pjCpu.separation.provider -eq 'CPUExecutionProvider') ("provider=$($pjCpu.separation.provider) log=" + (Get-LastMatchLine 'separate .*sep_id=sep_[a-z0-9]+ range='))

# Input focus shield regression: S while typing in an input must NOT start separation
$reqCountBeforeShield = Get-MatchCount 'separate .+project='
$startIn = Find-ById 'es-sep-start' 5
$typedIntoInput = $false
$shortcutBlocked = $false
$initialVal = ''
$afterVal = ''
if ($startIn) {
  try { $startIn.SetFocus() } catch {}
  $vpStart = $startIn.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
  $vpStart.SetValue('05:16.0')
  try { $startIn.SetFocus() } catch {}
  Start-Sleep -Milliseconds 300
  $initialVal = $vpStart.Current.Value
  Send-VkKey 0x53
  Start-Sleep -Seconds 2
  try {
    $freshEl = Find-ById 'es-sep-start' 3
    $vpFresh = $freshEl.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    $afterVal = $vpFresh.Current.Value
    $typedIntoInput = ($afterVal -ne $initialVal)
  } catch {}
  $shortcutBlocked = ((Get-MatchCount 'separate .+project=') -eq $reqCountBeforeShield)
}
Add-Result 'Input focus shields S key (typed s reached input but did not separate)' ($typedIntoInput -and $shortcutBlocked) ("initial='$initialVal' after='$afterVal' shortcutBlocked=$shortcutBlocked")

# Restore valid range display by committing unchanged values via Enter
if ($startIn) { try { $startIn.SetFocus() } catch {} }
Focus-App
if ($startIn) { try { $startIn.SetFocus() } catch {} }
[System.Windows.Forms.SendKeys]::SendWait('{ESCAPE}') | Out-Null
Set-RangeInputs '316' '328' '316' '328' | Out-Null

# Switch back to auto (DirectML preferred)
Select-ComboItemByUia 'es-sep-provider' '' 0 | Out-Null
Start-Sleep -Seconds 1

# Save clean listening samples for human verification (from run1 DirectML 316~328s)
Copy-Item $run1VoiceFile (Join-Path $AudioEv 'original_voice_directml_316-328.wav') -Force
Copy-Item $run1BgFile (Join-Path $AudioEv 'background_directml_316-328.wav') -Force
& $Ffmpeg -y -hide_banner -loglevel error -ss 316 -t 12 -i $mixWav -c:a pcm_f32le (Join-Path $AudioEv 'original_mix_316-328.wav') | Out-Null
# Also copy CPU 3s sample for reference
$cpuBgFile = Join-Path $Proj $pjCpu.separation.background.relPath
$cpuVoiceFile = Join-Path $Proj $pjCpu.separation.voice.relPath
if (Test-Path $cpuVoiceFile) { Copy-Item $cpuVoiceFile (Join-Path $AudioEv 'original_voice_cpu_317-320.wav') -Force }
if (Test-Path $cpuBgFile) { Copy-Item $cpuBgFile (Join-Path $AudioEv 'background_cpu_317-320.wav') -Force }

# Check no orphan worker while switching from separation worker to nothing (workers allowed alive while app running)
Write-Output ("  worker processes while app alive: " + (Get-WorkerProcessCount))

# =========================================================================
# 9. Restart recovery (no re-separation, waveforms cached, playback works, no orphans)
# =========================================================================
Write-Output '=== 9. restart recovery ==='
Close-AppGracefully
Start-Sleep -Seconds 2
$orphansAfterClose = Get-WorkerProcessCount
Add-Result 'No orphan separation worker processes after app close' ($orphansAfterClose -eq 0) ("workerCount=$orphansAfterClose")

if (Test-Path $LogFile) { Remove-Item $LogFile -Force -ErrorAction SilentlyContinue }
Start-Process -FilePath $Exe -ArgumentList '--webview-safe-mode' | Out-Null
Wait-CountIncrease 'open_project|load_project' 0 40 | Out-Null
Start-Sleep -Seconds 10
Focus-App

$pjr = Read-ProjectJson
$bgTrackR = @($pjr.tracks | Where-Object { $_.kind -eq 'background' })[0]
Add-Result 'Restart restores separation state & locked tracks' ($pjr.separation.status -eq 'done' -and $bgTrackR.locked -eq $true) ("status=$($pjr.separation.status) tracks=$($pjr.tracks.Count)")
Add-Result 'Restart restores persisted background gainDb=-8' ([math]::Abs([double]$bgTrackR.gainDb - (-8.0)) -lt 0.1) ("gainDb=$($bgTrackR.gainDb)")
Add-Result 'Restart does NOT re-run AI separation' ((Get-MatchCount 'separate .+range=[0-9]') -eq 0) ("separateStartLogCount=" + (Get-MatchCount 'separate .+range=[0-9]'))
$expDirCount = $preSepDirs.Count + 3
$actualDirCount = @(Get-ChildItem $sepRoot -Directory -Filter 'sep_*').Count
Add-Result 'Restart keeps exactly expected separation dirs (cancel added 0)' ($actualDirCount -eq $expDirCount) ("dirs=$actualDirCount expected=$expDirCount")

$bgCacheHit = $false
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline) {
  $n = Get-NameById 'es-wave-bg'
  if ($n -match 'peaksReady=true .*cached=true') { $bgCacheHit = $true; break }
  Start-Sleep -Milliseconds 800
}
$voiceCacheHit = $false
$deadline = (Get-Date).AddSeconds(20)
while ((Get-Date) -lt $deadline) {
  $nv = Get-NameById 'es-wave-voice'
  if ($nv -match 'peaksReady=true .*cached=true') { $voiceCacheHit = $true; break }
  Start-Sleep -Milliseconds 600
}
Add-Result 'Waveform disk cache hit after restart' ($bgCacheHit -and $voiceCacheHit) ("bg=" + (Get-NameById 'es-wave-bg') + " | voice=" + (Get-NameById 'es-wave-voice'))
Add-Result 'Subtitle count still 943 & SRT hash unchanged' ($pjr.subtitles.cueCount -eq 943 -and (Sha256 (Join-Path $Proj 'subtitles\subtitles.srt')) -eq $srtHashBefore) ("cueCount=$($pjr.subtitles.cueCount)")

# Playback after restart
$cBgr = Get-MatchCount "(?m)^.*audioengine .* mode=background videoMuted=.*$"
Invoke-ById 'es-listen-background' 10 | Out-Null
$tBgr = Get-Telemetry 'background' $cBgr 25
$playBgOk = ($null -ne $tBgr -and $tBgr.bgAdv -gt 1.4 -and $tBgr.voicePaused -eq 'true' -and $tBgr.bgVol -gt 0.3)
Add-Result 'After restart Background-only playback works' $playBgOk ($tBgr.raw)
Shot '12-after-restart-bg.png'

$cVor = Get-MatchCount "(?m)^.*audioengine .* mode=voice videoMuted=.*$"
Invoke-ById 'es-listen-voice' 10 | Out-Null
$tVor = Get-Telemetry 'voice' $cVor 25
$playVoOk = ($null -ne $tVor -and $tVor.voiceAdv -gt 1.4 -and $tVor.bgPaused -eq 'true' -and $tVor.voiceVol -gt 0)
Add-Result 'After restart Voice-only playback works' $playVoOk ($tVor.raw)
Shot '13-after-restart-voice.png'

# Final close & verify zero orphan worker processes
Close-AppGracefully
Start-Sleep -Seconds 2
Add-Result 'No orphan worker processes after final app close' ((Get-WorkerProcessCount) -eq 0) ("workerCount=" + (Get-WorkerProcessCount))

# Summary write (UTF8 no BOM)
$passCount = @($script:Results | Where-Object { $_.Ok }).Count
$failCount = @($script:Results | Where-Object { -not $_.Ok }).Count
$summaryObj = [pscustomobject]@{
  pass = $passCount
  fail = $failCount
  results = $script:Results
}
$jsonText = $summaryObj | ConvertTo-Json -Depth 5
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $Evidence 'e2e-results.json'), $jsonText, $utf8NoBom)

Write-Output ''
Write-Output '=== SUMMARY ==='
Write-Output ("PASS {0} / FAIL {1}" -f $passCount, $failCount)
if ($failCount -gt 0) {
  Write-Output 'FAILED ITEMS:'
  $script:Results | Where-Object { -not $_.Ok } | ForEach-Object { Write-Output ("  - {0}: {1}" -f $_.Name, $_.Detail) }
}
