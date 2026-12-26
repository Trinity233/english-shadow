# English Shadow - Playback modes / Clips / Recording / Subtitle UX E2E acceptance.
# Pure ASCII script for PowerShell 5.1 encoding safety. Console output forced to UTF-8 for logging.
# Tests on real user videos plus one disposable 60s real-speech imported project cleaned up afterwards.

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch {}
$OutputEncoding = New-Object System.Text.UTF8Encoding $false

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName Microsoft.VisualBasic

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32UX {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, int dwData, UIntPtr dwExtraInfo);
  [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
  [DllImport("imm32.dll")] public static extern IntPtr ImmGetDefaultIMEWnd(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr hWnd, uint msg, IntPtr wp, IntPtr lp);
  [DllImport("user32.dll")] public static extern IntPtr LoadKeyboardLayout(string pwszKLID, uint Flags);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);
  [DllImport("user32.dll")] public static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string cls, string title);
}
"@

$ExePath = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow\src-tauri\target\debug\english-shadow.exe'
$LibDir = Join-Path $env:LOCALAPPDATA 'EnglishShadow\Library'
$LogFile = Join-Path $env:LOCALAPPDATA 'EnglishShadow\logs\app.log'
$EvDir = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow\docs\playback-evidence'
$TempSpeechMp4 = '<USERPROFILE>\AppData\Local\Temp\es_e2e_speech_60s.mp4'
New-Item -ItemType Directory -Force -Path $EvDir | Out-Null

# Chinese labels matched via .NET regex unicode escapes (script stays pure ASCII)
$FULL_MODE_RE = '^\u5168\u89c6\u9891\u64ad\u653e\u6a21\u5f0f'
$CLIP_MODE_RE = '^\u7247\u6bb5\u8ddf\u8bfb\u6a21\u5f0f'

$results = New-Object System.Collections.ArrayList
$script:tempProjId = $null
$script:tempFolderName = $null

function Add-Result($name, $ok, $detail) {
  $b = [bool]$ok
  $status = if ($b) { 'PASS' } else { 'FAIL' }
  Write-Output ("[$status] $name :: $detail")
  $null = $results.Add([pscustomobject]@{ name = $name; ok = $b; detail = [string]$detail })
}

function Sha256($path) {
  if (-not (Test-Path $path)) { return 'MISSING' }
  return (Get-FileHash -Algorithm SHA256 -Path $path).Hash
}

function Get-LogText {
  if (-not (Test-Path $LogFile)) { return '' }
  return [System.IO.File]::ReadAllText($LogFile, [System.Text.Encoding]::UTF8)
}

function Get-LogCount($pattern) {
  return [regex]::Matches((Get-LogText), $pattern).Count
}

function Get-LastLogLine($pattern) {
  $lines = @(Get-Content $LogFile -Encoding UTF8 -ErrorAction SilentlyContinue | Where-Object { $_ -match $pattern })
  if ($lines.Count -gt 0) { return $lines[$lines.Count - 1] }
  return ''
}

function Wait-LogCount($pattern, $before, $timeoutSec) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    if ((Get-LogCount $pattern) -gt $before) { return $true }
    Start-Sleep -Milliseconds 400
  }
  return $false
}

function Get-App {
  $p = Get-Process english-shadow -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if ($p) { return [System.Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle) }
  return $null
}

function Find-ById($id, $sec = 6) {
  $deadline = (Get-Date).AddSeconds($sec)
  do {
    $app = Get-App
    if ($app) {
      $c = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
      $el = $app.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $c)
      if ($el) { return $el }
    }
    Start-Sleep -Milliseconds 250
  } while ((Get-Date) -lt $deadline)
  return $null
}

function Get-NameOf($id) {
  $el = Find-ById $id 4
  if ($el) { return $el.Current.Name }
  return ''
}

function Get-CueCountLabel {
  $s = Get-NameOf 'es-sub-header-status'
  $m = [regex]::Match($s, '^(\d+) ')
  if ($m.Success) { return [int]$m.Groups[1].Value }
  return -1
}

function Get-LastTelemetry($filterRegex) {
  $lines = Get-Content $LogFile -Encoding UTF8 -ErrorAction SilentlyContinue | Where-Object {
    ($_ -match 'bgPaused=') -and ($_ -match 'voicePaused=') -and ($_ -match 'recPaused=') -and ($_ -match 'videoMuted=')
  }
  if ($filterRegex -and $filterRegex -ne '') {
    $lines = $lines | Where-Object { $_ -match $filterRegex }
  }
  $arr = @($lines)
  if ($arr.Count -gt 0) { return $arr[$arr.Count - 1] }
  return ''
}

function Parse-Tel($line) {
  $h = @{}
  if (-not $line) { return $h }
  foreach ($m in [regex]::Matches($line, '(\w+)=([^ ]+)')) {
    $h[$m.Groups[1].Value] = $m.Groups[2].Value
  }
  return $h
}

function Invoke-El($el) {
  if (-not $el) { return $false }
  try {
    $ip = $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
    $ip.Invoke()
    Start-Sleep -Milliseconds 350
    return $true
  } catch {}
  return $false
}

function Invoke-ById($id, $sec = 6) {
  return (Invoke-El (Find-ById $id $sec))
}

function Click-MouseOnlyEl($el) {
  if (-not $el) { return $false }
  try {
    $r = $el.Current.BoundingRectangle
    if ($r.Width -le 0 -or $r.Height -le 0 -or $r.Width -gt 5000) { return $false }
    [Win32UX]::SetCursorPos([int]($r.Left + $r.Width / 2), [int]($r.Top + $r.Height / 2)) | Out-Null
    Start-Sleep -Milliseconds 100
    [Win32UX]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 50
    [Win32UX]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 300
    return $true
  } catch { return $false }
}

function Click-MouseById($id, $sec = 6) {
  return (Click-MouseOnlyEl (Find-ById $id $sec))
}

function Click-AtRatio($el, $frac) {
  if (-not $el) { return $false }
  $r = $el.Current.BoundingRectangle
  $x = [int]($r.Left + $r.Width * $frac)
  $y = [int]($r.Top + $r.Height / 2)
  [Win32UX]::SetCursorPos($x, $y) | Out-Null
  Start-Sleep -Milliseconds 100
  [Win32UX]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 50
  [Win32UX]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 300
  return $true
}

function Set-ImeEnglish {
  $p = Get-Process english-shadow -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if (-not $p) { return }
  $imeW = [Win32UX]::ImmGetDefaultIMEWnd($p.MainWindowHandle)
  if ($imeW -ne [IntPtr]::Zero) {
    [Win32UX]::SendMessage($imeW, 0x0283, [IntPtr]6, [IntPtr]0) | Out-Null
    [Win32UX]::SendMessage($imeW, 0x0283, [IntPtr]2, [IntPtr]0) | Out-Null
  }
}

function Release-Modifiers {
  foreach ($vk in @(0x10, 0x11, 0x12)) {
    [Win32UX]::keybd_event([byte]$vk, 0, 2, [UIntPtr]::Zero)
  }
  Start-Sleep -Milliseconds 60
}

function Set-UsKeyboardLayout {
  $p = Get-Process english-shadow -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if (-not $p) { return }
  $hkl = [Win32UX]::LoadKeyboardLayout('00000409', 1)
  [Win32UX]::PostMessage($p.MainWindowHandle, 0x0050, [IntPtr]::Zero, $hkl) | Out-Null
  $w0 = [Win32UX]::FindWindowEx($p.MainWindowHandle, [IntPtr]::Zero, 'WRY_WEBVIEW', $null)
  if ($w0 -ne [IntPtr]::Zero) {
    [Win32UX]::PostMessage($w0, 0x0050, [IntPtr]::Zero, $hkl) | Out-Null
  }
  Start-Sleep -Milliseconds 150
}

function Focus-Neutral {
  Set-UsKeyboardLayout
  # Click on mode badge span (present in UIA via role=note, has NO onClick handler -> zero side effects, native renderer focus)
  $badge = Find-ById 'es-play-mode-badge' 2
  if ($badge) {
    $r = $badge.Current.BoundingRectangle
    [Win32UX]::SetCursorPos([int]($r.Left + $r.Width / 2), [int]($r.Top + $r.Height / 2)) | Out-Null
    Start-Sleep -Milliseconds 60
    [Win32UX]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 40
    [Win32UX]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 120
  }
  Set-ImeEnglish
  Release-Modifiers
  Start-Sleep -Milliseconds 100
}

function Send-VkKey($vk, $scan, $ext = $false, $needFocus = $true) {
  if ($needFocus) { Focus-Neutral }
  $fl = [uint32]0
  if ($ext) { $fl = [uint32]1 }
  [Win32UX]::keybd_event([byte]$vk, [byte]$scan, $fl, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 70
  [Win32UX]::keybd_event([byte]$vk, [byte]$scan, (2 -bor $fl), [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 200
}

function Send-CtrlCombo($vk, $scan, $ext = $false, $needFocus = $true) {
  if ($needFocus) { Focus-Neutral }
  $fl = [uint32]0
  if ($ext) { $fl = [uint32]1 }
  [Win32UX]::keybd_event(0x11, 0x1D, $fl, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 100
  [Win32UX]::keybd_event([byte]$vk, [byte]$scan, $fl, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 70
  [Win32UX]::keybd_event([byte]$vk, [byte]$scan, (2 -bor $fl), [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 90
  [Win32UX]::keybd_event(0x11, 0x1D, (2 -bor $fl), [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 200
}

function Set-ValueById($id, $val) {
  $el = Find-ById $id 6
  if (-not $el) { return $false }
  try {
    $vp = $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    $vp.SetValue([string]$val)
    Start-Sleep -Milliseconds 250
    return $true
  } catch { return $false }
}

function Set-TimeInputAndEnter($id, $val) {
  $el = Find-ById $id 6
  if (-not $el) { return $false }
  try { $el.SetFocus() } catch {}
  $vp = $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
  $vp.SetValue([string]$val)
  Start-Sleep -Milliseconds 250
  $el2 = Find-ById $id 4
  if ($el2) { try { $el2.SetFocus() } catch {} }
  Start-Sleep -Milliseconds 200
  Set-UsKeyboardLayout
  # Send Enter to commit current input value via component onKeyDown handler
  [Win32UX]::keybd_event(0x0D, 0x1C, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 60
  [Win32UX]::keybd_event(0x0D, 0x1C, 2, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 600
  return $true
}

function Open-Folder($folder) {
  $ok = Click-MouseById "es-tree-item-$folder" 8
  Start-Sleep -Seconds 3
  return $ok
}

function Read-Pj($folder) {
  return (Get-Content (Join-Path $LibDir "$folder\project.json") -Raw -Encoding UTF8 | ConvertFrom-Json)
}

function Shot($name) {
  try {
    $app = Get-App
    if (-not $app) { return }
    $r = $app.Current.BoundingRectangle
    if ($r.Width -le 0 -or $r.Height -le 0 -or $r.Width -gt 5000) { return }
    $bmp = New-Object System.Drawing.Bitmap([int]$r.Width, [int]$r.Height)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen([int]$r.Left, [int]$r.Top, 0, 0, $bmp.Size)
    $bmp.Save((Join-Path $EvDir $name), [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $bmp.Dispose()
  } catch { Write-Output ("Shot err: " + $_.Exception.Message) }
}

function Get-RenderedCueIds($prefix) {
  $list = Find-ById 'es-sub-list' 5
  if (-not $list) { return @() }
  $all = $list.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
  $ids = @()
  for ($i = 0; $i -lt $all.Count; $i++) {
    $aid = $all[$i].Current.AutomationId
    if ($aid -and $aid.StartsWith($prefix)) {
      $ids += $aid.Substring($prefix.Length)
    }
  }
  return @($ids | Select-Object -Unique)
}

# Clean environment before running
Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

$libRootDir = Join-Path $env:LOCALAPPDATA 'EnglishShadow'
$bakDir = Join-Path $env:TEMP ("es_ux_e2e_backup2_" + (Get-Date -Format 'yyyyMMdd_HHmmss'))
New-Item -ItemType Directory -Force -Path $bakDir | Out-Null
Copy-Item (Join-Path $libRootDir 'Library\library.json') (Join-Path $bakDir 'library.json') -Force
Copy-Item (Join-Path $libRootDir 'settings.json') (Join-Path $bakDir 'settings.json') -Force
$v4Dir = Join-Path $LibDir 'Video_004'
foreach ($f in @('subtitles.json', 'subtitles.srt', 'subtitles.vtt')) {
  $src = Join-Path $v4Dir "subtitles\$f"
  if (Test-Path $src) { Copy-Item $src (Join-Path $bakDir $f) -Force }
}
$v4SrtHash0 = Sha256 (Join-Path $v4Dir 'subtitles\subtitles.srt')
$v4Mp4Hash0 = Sha256 (Join-Path $v4Dir 'source\original_video.mp4')
$v4Pj0 = Read-Pj 'Video_004'
$origClipsCount = @($v4Pj0.clips).Count

if (Test-Path $LogFile) { Remove-Item $LogFile -Force }
Start-Process -FilePath $ExePath -ArgumentList @('--webview-safe-mode', '--import', $TempSpeechMp4) | Out-Null
Start-Sleep -Seconds 14

try {
  $libIndex = Get-Content (Join-Path $LibDir 'library.json') -Raw -Encoding UTF8 | ConvertFrom-Json
  $tmpEntry = $libIndex.projects | Where-Object { $_.folderName -notin @('Video_001', 'Video_002', 'Video_004') } | Select-Object -First 1
  if ($tmpEntry) {
    $script:tempProjId = $tmpEntry.projectId
    $script:tempFolderName = $tmpEntry.folderName
  }
  Add-Result 'Disposable 60s real-speech project imported via app CLI' ($null -ne $script:tempProjId) ("tempProject=$script:tempFolderName id=$script:tempProjId")

  # Phase A: Long-running transcription on Video_001 -> switch projects while running
  Open-Folder 'Video_001' | Out-Null
  $btnT1 = Find-ById 'es-btn-transcribe' 8
  Click-MouseOnlyEl $btnT1 | Out-Null
  $t1Id = (Read-Pj 'Video_001').projectId
  $tRunning1 = Wait-LogCount "transcribe .*project=$t1Id" 0 25
  Start-Sleep -Seconds 2

  Open-Folder 'Video_004' | Out-Null
  $v4ListRunning = Find-ById 'es-sub-list' 6
  $v4CueCountRunning = Get-CueCountLabel
  $bannerR = Find-ById 'es-sub-progress' 3
  $notCovered = $false
  $bannerH = 0.0
  if ($v4ListRunning) {
    if ($bannerR) {
      $br1 = $bannerR.Current.BoundingRectangle
      $br2 = $v4ListRunning.Current.BoundingRectangle
      $bannerH = $br1.Height
      $notCovered = ($br1.Bottom -le $br2.Top + 2) -and ($bannerH -lt 170)
    } else {
      $notCovered = $true
    }
  }
  $bannerForV1 = $false
  if ($bannerR) { $bannerForV1 = ($bannerR.Current.Name -match 'Video_001') }
  Add-Result 'During Video_001 transcription, switching to Video_004 keeps 943 subtitles visible and uncovered' ($tRunning1 -and $v4ListRunning -ne $null -and $v4CueCountRunning -eq 943 -and $notCovered -and ($bannerR -eq $null -or $bannerForV1)) ("started=$tRunning1 v4Cues=$v4CueCountRunning bannerH=$bannerH notCovered=$notCovered bannerForV1=$bannerForV1")
  Shot '01-running-transcribe-switch-to-v4-subtitles-uncovered.png'

  Open-Folder 'Video_002' | Out-Null
  $bannerOnV2 = Find-ById 'es-sub-progress' 4
  $genOnV2 = Find-ById 'es-btn-transcribe' 4
  $v2ListOnV2 = Find-ById 'es-sub-list' 2
  Add-Result 'Switching to unsubtitled Video_002 shows its own view with non-blocking task banner above' ($bannerOnV2 -ne $null -and $genOnV2 -ne $null -and $v2ListOnV2 -eq $null) ("banner=" + ($bannerOnV2 -ne $null) + " ownGenerateBtn=" + ($genOnV2 -ne $null) + " noForeignList=" + ($v2ListOnV2 -eq $null))
  Shot '02-switch-to-video2-own-state-with-banner.png'

  Invoke-ById 'es-btn-cancel-transcribe' 5 | Out-Null
  $deadlineCancel = (Get-Date).AddSeconds(45)
  while ((Get-Date) -lt $deadlineCancel) {
    if ((Find-ById 'es-sub-progress' 1) -eq $null) { break }
    Start-Sleep -Milliseconds 600
  }
  Start-Sleep -Seconds 2
  $bannerGoneAfterCancel = (Find-ById 'es-sub-progress' 2) -eq $null
  $v1SubAfterCancel = (Read-Pj 'Video_001').subtitles
  Add-Result 'Cancel running subtitle generation from banner works without leaving partial subtitles' ($bannerGoneAfterCancel -and $null -eq $v1SubAfterCancel) ("bannerGone=$bannerGoneAfterCancel v1SubRef=" + ($null -ne $v1SubAfterCancel))

  # Phase B: Transcription on temp 60s speech project, switch to Video_004, verify completion does not cross-write
  Open-Folder $script:tempFolderName | Out-Null
  Start-Sleep -Seconds 2
  Click-MouseById 'es-btn-transcribe' 10 | Out-Null
  $tmpStartLogged = Wait-LogCount "transcribe .*project=$($script:tempProjId)" 0 20
  Click-MouseById 'es-tree-item-Video_004' 8 | Out-Null
  Start-Sleep -Seconds 3

  $deadlineTmpDone = (Get-Date).AddSeconds(120)
  $tmpCueCountDone = 0
  while ((Get-Date) -lt $deadlineTmpDone) {
    $pjTmp = Read-Pj $script:tempFolderName
    if ($pjTmp.subtitles -and $pjTmp.subtitles.cueCount -gt 0) {
      $tmpCueCountDone = [int]$pjTmp.subtitles.cueCount
      break
    }
    Start-Sleep -Seconds 1.5
  }
  Start-Sleep -Seconds 3
  $v4CuesAfterTmpDone = Get-CueCountLabel
  $v4ListAfterTmpDone = Find-ById 'es-sub-list' 5
  $v4SrtAfterTmpDone = Sha256 (Join-Path $v4Dir 'subtitles\subtitles.srt')
  Add-Result 'Background transcription completion on temp project does not cross-write into open Video_004 subtitle list' ($tmpStartLogged -and $tmpCueCountDone -gt 0 -and $v4CuesAfterTmpDone -eq 943 -and $v4ListAfterTmpDone -ne $null -and $v4SrtAfterTmpDone -eq $v4SrtHash0) ("tmpCues=$tmpCueCountDone v4LabelCues=$v4CuesAfterTmpDone v4SrtHashSame=" + ($v4SrtAfterTmpDone -eq $v4SrtHash0))

  # Subtitle edit/confirm tests on the disposable temp project's own real subtitles
  Open-Folder $script:tempFolderName | Out-Null
  $tmpListLoaded = Find-ById 'es-sub-list' 10
  $tmpInitialCueCount = Get-CueCountLabel

  $cueTextIds = Get-RenderedCueIds 'es-sub-text-'
  $fontEnlargeOk = $false
  $fontDetail = 'no rendered cues'
  if ($cueTextIds.Count -gt 0) {
    $firstCid = $cueTextIds[0]
    Invoke-ById "es-cue-time-$firstCid" 5 | Out-Null
    Start-Sleep -Seconds 2
    $activeRow = Find-ById 'es-sub-item-active' 5
    $fontLabel = Get-NameOf 'es-sub-font-state'
    $activeH = if ($activeRow) { $activeRow.Current.BoundingRectangle.Height } else { 0 }
    $fontEnlargeOk = ($activeRow -ne $null -and $fontLabel -match '18px' -and $activeH -gt 90)
    $fontDetail = "fontLabel='$fontLabel' activeH=$activeH"

    $gcond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, 'es-sub-item')
    $rows = $tmpListLoaded.FindAll([System.Windows.Automation.TreeScope]::Descendants, $gcond)
    $rects = @()
    for ($i = 0; $i -lt $rows.Count; $i++) {
      $br = $rows[$i].Current.BoundingRectangle
      if ($br.Height -gt 0) { $rects += $br }
    }
    if ($activeRow) { $rects += $activeRow.Current.BoundingRectangle }
    $tops = $rects | Sort-Object Top
    $overlap = $false
    for ($k = 1; $k -lt $tops.Count; $k++) {
      if ($tops[$k].Top -lt ($tops[$k - 1].Bottom - 1.5)) { $overlap = $true }
    }
    $fontDetail += " rowsChecked=$($tops.Count) overlap=$overlap"
    $fontEnlargeOk = $fontEnlargeOk -and (-not $overlap)
  }
  Add-Result 'Current-time subtitle enlarged to 18px with taller non-overlapping row' $fontEnlargeOk $fontDetail

  $esListBox = Find-ById 'es-sub-list' 3
  if ($esListBox) {
    $lr = $esListBox.Current.BoundingRectangle
    [Win32UX]::SetCursorPos([int]($lr.Left + $lr.Width / 2), [int]($lr.Top + 100)) | Out-Null
    [Win32UX]::mouse_event(0x0800, 0, 0, 120, [UIntPtr]::Zero)
    Start-Sleep -Seconds 1
  }
  $fontLabelAfterScroll = Get-NameOf 'es-sub-font-state'
  Add-Result 'Scrolling subtitle list keeps current-time subtitle enlarged font marker' ($fontLabelAfterScroll -match '18px' -or $cueTextIds.Count -eq 0) ("fontLabelAfterScroll='$fontLabelAfterScroll'")

  # Edit subtitle + Ctrl+S inside textarea (clipboard paste avoids WebView2 textarea ValuePattern.SetValue bug)
  $editOk = $false; $editDetail = ''
  try {
    $markerText = 'E2E CtrlS Marker Alpha 777'
    $cueTextIds = Get-RenderedCueIds 'es-sub-text-'
    if ($cueTextIds.Count -gt 0) {
      $editCid = $cueTextIds[[math]::Min(1, $cueTextIds.Count - 1)]
      Click-MouseById "es-sub-text-$editCid" 5 | Out-Null
      $ta = Find-ById 'es-sub-textarea' 5
      if ($ta) {
        Set-UsKeyboardLayout
        Click-MouseOnlyEl $ta | Out-Null
        Start-Sleep -Milliseconds 200
        Set-Clipboard -Value $markerText

        # Ctrl+A select existing text in textarea, Ctrl+V paste marker (native React onChange path)
        foreach ($kv in @(@(0x41, 0x1E, 0x56), @(0x53, 0x1F, 0))) {
          if ($kv[0] -eq 0x53) { break }
        }
        [Win32UX]::keybd_event(0x11, 0x1D, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 80
        [Win32UX]::keybd_event(0x41, 0x1E, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 60
        [Win32UX]::keybd_event(0x41, 0x1E, 2, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 80
        [Win32UX]::keybd_event(0x56, 0x2F, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 60
        [Win32UX]::keybd_event(0x56, 0x2F, 2, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 80
        [Win32UX]::keybd_event(0x11, 0x1D, 2, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 600

        $taNow = Find-ById 'es-sub-textarea' 3
        $taVp = $taNow.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
        $valNow = $taVp.Current.Value

        # Ensure focus still inside textarea, then press Ctrl+S (must work while editing!)
        $foEl = [System.Windows.Automation.AutomationElement]::FocusedElement
        $focusBeforeSave = if ($foEl) { $foEl.Current.AutomationId } else { '' }
        $manualBefore = Get-LogCount 'save_subtitles .*manual=true'
        [Win32UX]::keybd_event(0x11, 0x1D, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 80
        [Win32UX]::keybd_event(0x53, 0x1F, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 60
        [Win32UX]::keybd_event(0x53, 0x1F, 2, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 80
        [Win32UX]::keybd_event(0x11, 0x1D, 2, [UIntPtr]::Zero)
        $manualOk = Wait-LogCount 'save_subtitles .*manual=true' $manualBefore 6
        Start-Sleep -Seconds 1

        $srtText = Get-Content (Join-Path $LibDir "$($script:tempFolderName)\subtitles\subtitles.srt") -Raw -Encoding UTF8
        $srtHasMarker = $srtText.Contains($markerText)
        $editOk = ($valNow -eq $markerText -and $srtHasMarker -and $manualOk -and $focusBeforeSave -eq 'es-sub-textarea')
        $editDetail = "taValOk=" + ($valNow -eq $markerText) + " focusBeforeCtrlS=$focusBeforeSave manualSaveLogged=$manualOk srtHasMarker=$srtHasMarker"
        Shot '03-temp-subtitle-edit-ctrls-saved.png'
      } else {
        $editDetail = 'textarea missing after physical click on cue text'
      }
    }
  } catch {
    $editDetail = 'exception: ' + $_.Exception.Message
  }
  Add-Result 'Edit subtitle text and Ctrl+S saves immediately to SRT/JSON while textarea focused' $editOk $editDetail

  # Single delete confirm/cancel + undo on temp project
  $cntBeforeDel = (Read-Pj $script:tempFolderName).subtitles.cueCount
  $delBtnIds = Get-RenderedCueIds 'es-btn-del-cue-'
  $delCancelOk = $false; $delConfirmUndoOk = $false
  $delDetail = 'no del buttons rendered'
  if ($delBtnIds.Count -gt 0) {
    $dCid = $delBtnIds[0]
    Invoke-ById "es-btn-del-cue-$dCid" 5 | Out-Null
    $confirmVisible = (Find-ById 'es-btn-confirm-delete-cue' 3) -ne $null
    $countAtPrompt = (Read-Pj $script:tempFolderName).subtitles.cueCount
    Shot '04-temp-subtitle-delete-confirm.png'
    Invoke-ById 'es-btn-cancel-delete-cue' 3 | Out-Null
    Start-Sleep -Seconds 1
    $countAfterCancel = (Read-Pj $script:tempFolderName).subtitles.cueCount
    $delCancelOk = ($confirmVisible -and $countAtPrompt -eq $cntBeforeDel -and $countAfterCancel -eq $cntBeforeDel -and (Find-ById 'es-btn-confirm-delete-cue' 1) -eq $null)

    Invoke-ById "es-btn-del-cue-$dCid" 5 | Out-Null
    Invoke-ById 'es-btn-confirm-delete-cue' 3 | Out-Null
    Start-Sleep -Seconds 2
    $countAfterConfirm = (Read-Pj $script:tempFolderName).subtitles.cueCount
    Send-CtrlCombo 0x5A 0x2C $false $true
    Start-Sleep -Seconds 2
    $countAfterUndo = (Read-Pj $script:tempFolderName).subtitles.cueCount
    $delConfirmUndoOk = ($countAfterConfirm -eq $cntBeforeDel - 1 -and $countAfterUndo -eq $cntBeforeDel)
    $delDetail = "before=$cntBeforeDel confirmShown=$confirmVisible afterCancel=$countAfterCancel afterConfirm=$countAfterConfirm afterUndo=$countAfterUndo"
  }
  Add-Result 'Subtitle delete shows inline confirm and Cancel aborts without deletion' $delCancelOk $delDetail
  Add-Result 'Confirmed subtitle delete updates file and Ctrl+Z restores it' $delConfirmUndoOk $delDetail

  # Refresh cancel + confirmed refresh backup + cancel + Undo on temp project
  Invoke-ById 'es-btn-refresh-subtitles' 6 | Out-Null
  $tmpDlgOpen = (Find-ById 'es-dialog-confirm-refresh' 4) -ne $null
  Invoke-ById 'es-btn-refresh-cancel' 3 | Out-Null
  Start-Sleep -Seconds 1
  $tmpCancelOk = ($tmpDlgOpen -and (Find-ById 'es-dialog-confirm-refresh' 1) -eq $null -and (Read-Pj $script:tempFolderName).subtitles.cueCount -eq $cntBeforeDel)

  $backupsBeforeR = @(Get-ChildItem (Join-Path $LibDir "$($script:tempFolderName)\subtitles\backups") -Directory -ErrorAction SilentlyContinue).Count
  Invoke-ById 'es-btn-refresh-subtitles' 5 | Out-Null
  Invoke-ById 'es-btn-refresh-confirm' 5 | Out-Null
  $clearConfirmedOk = Wait-LogCount 'clear_subtitles .*confirmed=true backup=' 0 15
  $backupsAfterR = @(Get-ChildItem (Join-Path $LibDir "$($script:tempFolderName)\subtitles\backups") -Directory -ErrorAction SilentlyContinue).Count
  $newestBackup = Get-ChildItem (Join-Path $LibDir "$($script:tempFolderName)\subtitles\backups") -Directory -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1
  $backupHasSrt = ($newestBackup -and (Test-Path (Join-Path $newestBackup.FullName 'subtitles.srt')))
  Invoke-ById 'es-btn-cancel-transcribe' 5 | Out-Null
  $deadlineRst = (Get-Date).AddSeconds(45)
  while ((Get-Date) -lt $deadlineRst) {
    $ubEl = Find-ById 'es-btn-undo-subtitle' 2
    if ($ubEl -and $ubEl.Current.IsEnabled) { break }
    Start-Sleep -Milliseconds 600
  }
  Start-Sleep -Seconds 2
  Invoke-ById 'es-btn-undo-subtitle' 5 | Out-Null
  Start-Sleep -Seconds 3
  $tmpCuesRestoredByUndo = Get-CueCountLabel
  Add-Result 'Refresh cancel preserves data; confirmed refresh backs up to disk then cancel+Undo restores' ($tmpCancelOk -and $clearConfirmedOk -and $backupsAfterR -gt $backupsBeforeR -and $backupHasSrt -and $tmpCuesRestoredByUndo -eq $cntBeforeDel) ("cancelOk=$tmpCancelOk clearConfirmed=$clearConfirmedOk backups=$backupsBeforeR->$backupsAfterR backupSrt=$backupHasSrt restoredCues=$tmpCuesRestoredByUndo expected=$cntBeforeDel")

  # Switch back to Video_004
  Open-Folder 'Video_004' | Out-Null
  Start-Sleep -Seconds 3

  $noExpand = (Find-ById 'es-btn-toggle-timeline-size' 1) -eq $null
  $verSel = Find-ById 'es-sep-version' 5
  $verVal = if ($verSel) { $verSel.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } else { '' }
  Add-Result 'Version dropdown uses MM:SS.d and redundant Expand/Collapse button is gone' ($noExpand -and $verVal -match '\d{2}:\d{2}\.\d~\d{2}:\d{2}\.\d' -and $verVal -notmatch '\d+~\d+s') ("verVal='$verVal' noExpand=$noExpand")

  $zoomBefore = Get-NameOf 'es-zoom-level'
  $wTarget = Find-ById 'es-wave-voice' 5
  if ($wTarget) {
    $r = $wTarget.Current.BoundingRectangle
    [Win32UX]::SetCursorPos([int]($r.Left + $r.Width / 2), [int]($r.Top + $r.Height / 2)) | Out-Null
    Start-Sleep -Milliseconds 120
    [Win32UX]::keybd_event(0x11, 0x1D, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 120
    # Win32 mouse_event +120 = wheel UP = browser deltaY < 0 = zoom IN in editors
    [Win32UX]::mouse_event(0x0800, 0, 0, 120, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 200
    [Win32UX]::keybd_event(0x11, 0x1D, 2, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 1000
  }
  $zoomAfter = Get-NameOf 'es-zoom-level'
  $zBeforeNum = 0; $zAfterNum = 0
  [void][int]::TryParse(($zoomBefore -replace '%',''), [ref]$zBeforeNum)
  [void][int]::TryParse(($zoomAfter -replace '%',''), [ref]$zAfterNum)
  Add-Result 'Ctrl+mouse wheel zooms waveform timeline proportionally' ($wTarget -ne $null -and $zAfterNum -gt $zBeforeNum -and $zAfterNum -le 135) ("zoom '$zoomBefore' -> '$zoomAfter'")
  Invoke-ById 'es-btn-view-full' 5 | Out-Null
  Start-Sleep -Seconds 1

  # Fullscreen via F keyboard -> Esc keyboard
  $fsLogBefore = Get-LogCount 'set_fullscreen true'
  Send-VkKey 0x46 0x21 $false $true
  $fsEntered = Wait-LogCount 'set_fullscreen true' $fsLogBefore 6
  Start-Sleep -Seconds 2
  $tlGoneFs = (Find-ById 'es-sep-panel' 1) -eq $null -and (Find-ById 'es-clip-panel' 1) -eq $null
  $subGoneFs = (Find-ById 'es-btn-save-subtitles' 1) -eq $null
  $barGoneFs = (Find-ById 'es-btn-play' 1) -eq $null
  $exitFsBtn = Find-ById 'es-btn-exit-fs-float' 4
  $appElFs = Get-App
  $wrFs = $appElFs.Current.BoundingRectangle
  $sw = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds.Width
  $sh = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds.Height
  $coversFs = ($wrFs.Width -ge ($sw - 4)) -and ($wrFs.Height -ge ($sh - 4))
  Add-Result 'F key enters true fullscreen with zero timeline/panel/bottom-bar UI on screen' ($fsEntered -and $tlGoneFs -and $subGoneFs -and $barGoneFs -and $exitFsBtn -ne $null -and $coversFs) ("fKeyLog=$fsEntered tlGone=$tlGoneFs subGone=$subGoneFs barGone=$barGoneFs rect=${wrFs.Width}x${wrFs.Height} screen=${sw}x${sh}")
  Shot '05-true-fullscreen-clean.png'
  [Win32UX]::keybd_event(0x1B, 0x01, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 80
  [Win32UX]::keybd_event(0x1B, 0x01, 2, [UIntPtr]::Zero)
  Start-Sleep -Seconds 3
  $restoredAfterFs = (Find-ById 'es-sep-panel' 8) -ne $null -and (Find-ById 'es-btn-save-subtitles' 5) -ne $null
  Add-Result 'Esc keyboard shortcut exits fullscreen and restores workspace' $restoredAfterFs "restored=$restoredAfterFs"

  # C key keyboard: start -> Ctrl+Z undo start -> C + ArrowRight x2 + C build extra clip
  $cLogBefore = Get-LogCount '\[ui\] clip .*start='
  Send-VkKey 0x43 0x2E $false $true
  $cStartOk = Wait-LogCount '\[ui\] clip .*start=' $cLogBefore 6
  $undoStartPatternCount = Get-LogCount 'clip \u64a4\u9500\u8d77\u70b9'
  Send-CtrlCombo 0x5A 0x2C $false $true
  Start-Sleep -Seconds 2
  $cUndoStartOk = ((Get-LogCount 'clip \u64a4\u9500\u8d77\u70b9') -gt $undoStartPatternCount)

  $cCreateBefore = Get-LogCount 'clip \u521b\u5efa .*start=[0-9.]+ end=[0-9.]+'
  Send-VkKey 0x43 0x2E $false $true
  Send-VkKey 0x27 0x4D $true $true
  Send-VkKey 0x27 0x4D $true $true
  Send-VkKey 0x43 0x2E $false $true
  Start-Sleep -Seconds 2.5
  $cCreatedExtra = ((Get-LogCount 'clip \u521b\u5efa .*start=[0-9.]+ end=[0-9.]+') -gt $cCreateBefore)
  Add-Result 'C key records start, Ctrl+Z withdraws start, and C+ArrowRight+C creates new clip' ($cStartOk -and $cUndoStartOk -and $cCreatedExtra) ("startLogged=$cStartOk undoStartLogged=$cUndoStartOk cCreateExtra=$cCreatedExtra")

  # Create exact Clip A [316.5, 322.5] and Clip B [323.0, 327.5]
  Invoke-ById 'es-btn-add-clip-12s' 5 | Out-Null
  Start-Sleep -Seconds 1.5
  Set-TimeInputAndEnter 'es-clip-start-input' '316.5' | Out-Null
  Set-TimeInputAndEnter 'es-clip-end-input' '322.5' | Out-Null
  Focus-Neutral
  Start-Sleep -Seconds 2

  Invoke-ById 'es-btn-add-clip-12s' 5 | Out-Null
  Start-Sleep -Seconds 1.5
  Set-TimeInputAndEnter 'es-clip-start-input' '323.0' | Out-Null
  Set-TimeInputAndEnter 'es-clip-end-input' '327.5' | Out-Null
  Focus-Neutral
  Start-Sleep -Seconds 2

  $pjBounds = Read-Pj 'Video_004'
  $clipA = $pjBounds.clips | Where-Object { [math]::Abs($_.startSec - 316.5) -lt 0.05 -and [math]::Abs($_.endSec - 322.5) -lt 0.05 } | Select-Object -First 1
  $clipB = $pjBounds.clips | Where-Object { [math]::Abs($_.startSec - 323.0) -lt 0.05 -and [math]::Abs($_.endSec - 327.5) -lt 0.05 } | Select-Object -First 1
  Add-Result 'Exact clip boundary timecode inputs persist to project.json' ($clipA -ne $null -and $clipB -ne $null) ("clipA=" + $(if($clipA){"$($clipA.startSec)~$($clipA.endSec)"}else{'missing'}) + " clipB=" + $(if($clipB){"$($clipB.startSec)~$($clipB.endSec)"}else{'missing'}))

  if ($clipA -and $clipB) {
    $clipAId = $clipA.clipId
    $clipBId = $clipB.clipId

    # Full Video mode playback outside clips & separation, and across 328s
    $rulerEl = Find-ById 'es-ruler-track' 5
    Click-AtRatio $rulerEl 0.05 | Out-Null
    Start-Sleep -Seconds 1
    $pausedLines = @(Get-Content $LogFile -Encoding UTF8 | Where-Object { $_ -match '\[ui\] pause$' -or $_ -match 'audioengine play mode=' })
    $lastPP = $pausedLines[-1]
    if (-not $lastPP -or $lastPP -match '\[ui\] pause$') { Invoke-ById 'es-btn-play' 5 | Out-Null }
    Start-Sleep -Seconds 4.5
    $telFullFar = Parse-Tel (Get-LastTelemetry 'mode=full')
    $badgeFull = Get-NameOf 'es-play-mode-badge'
    Add-Result 'Default Full Video mode plays original mix freely outside clips/separation' ($badgeFull -match $FULL_MODE_RE -and $telFullFar.Count -gt 0 -and $telFullFar['videoMuted'] -eq 'false' -and $telFullFar['bgPaused'] -eq 'true' -and $telFullFar['voicePaused'] -eq 'true' -and [double]$telFullFar['videoAdv'] -gt 1.5) (Get-LastTelemetry 'mode=full')
    Write-Output ("  Full telemetry far: " + (Get-LastTelemetry 'mode=full'))

    # Seek near ~326s on ruler and ensure playing -> verify crossing 328s
    Click-AtRatio $rulerEl 0.1023 | Out-Null
    Start-Sleep -Seconds 1
    $pausedLines2 = @(Get-Content $LogFile -Encoding UTF8 | Where-Object { $_ -match '\[ui\] pause$' -or $_ -match 'audioengine play mode=' })
    $lastPP2 = $pausedLines2[-1]
    if ($lastPP2 -match '\[ui\] pause$') { Invoke-ById 'es-btn-play' 5 | Out-Null }
    Start-Sleep -Seconds 7
    $telCross328 = Parse-Tel (Get-LastTelemetry 'mode=full')
    $tNowCross = if ($telCross328.ContainsKey('t')) { [double]$telCross328['t'] } else { 0 }
    Add-Result 'Full Video mode crosses separation boundary 328s freely without pause or original-mix switch' ($tNowCross -gt 328.2 -and $telCross328['videoMuted'] -eq 'false' -and $telCross328['voicePaused'] -eq 'true') ("t=$tNowCross line=" + (Get-LastTelemetry 'mode=full'))

    # Click Original Voice lane segment for Clip A -> enters clip follow from start 316.5
    $origVoiceTrackId = ($pjBounds.tracks | Where-Object { $_.kind -eq 'originalVoice' } | Select-Object -First 1).trackId
    $vLaneBody = Find-ById "es-lane-body-$origVoiceTrackId" 5
    $clickedLaneOk = $false
    if ($vLaneBody) {
      Click-AtRatio $vLaneBody (319.5 / 3185.18) | Out-Null
      $clickedLaneOk = $true
    }
    Start-Sleep -Seconds 3.5
    $telClipAOrig = Parse-Tel (Get-LastTelemetry "mode=clip .*voiceSource=original")
    $badgeClipA = Get-NameOf 'es-play-mode-badge'
    $enterALog = Get-LastLogLine 'start=316.500 end=322.500'
    Write-Output ("  ClipA orig telemetry: " + (Get-LastTelemetry "mode=clip .*voiceSource=original"))
    Add-Result 'Clicking Original Voice track in Clip A enters follow from start (bg+voice, video muted, rec paused)' ($clickedLaneOk -and $badgeClipA -match $CLIP_MODE_RE -and $enterALog -ne '' -and $telClipAOrig.Count -gt 0 -and $telClipAOrig['videoMuted'] -eq 'true' -and $telClipAOrig['bgPaused'] -eq 'false' -and $telClipAOrig['voicePaused'] -eq 'false' -and $telClipAOrig['recPaused'] -eq 'true' -and [double]$telClipAOrig['voiceAdv'] -gt 1.0 -and [double]$telClipAOrig['recAdv'] -lt 0.1) $enterALog
    Shot '06-clip-follow-original-voice-mode.png'

    # Space manual pause in clip mode
    Send-VkKey 0x20 0x39 $false $true
    Start-Sleep -Seconds 2
    $badgeAfterPause = Get-NameOf 'es-play-mode-badge'
    $telAfterPause = Parse-Tel (Get-LastTelemetry "mode=clip .*voiceSource=original")
    Add-Result 'Space manually pauses clip follow playback while remaining in Clip Follow mode' ($badgeAfterPause -match $CLIP_MODE_RE -and $telAfterPause['bgPaused'] -eq 'true' -and $telAfterPause['voicePaused'] -eq 'true') ("badge='$badgeAfterPause' bgPaused=" + $telAfterPause['bgPaused'] + " voicePaused=" + $telAfterPause['voicePaused'])

    # V-key recording on Clip A
    Invoke-ById "es-clip-chip-$clipAId" 8 | Out-Null
    Start-Sleep -Seconds 2
    Invoke-ById 'es-btn-exit-clip' 5 | Out-Null
    Start-Sleep -Seconds 1

    $recsBeforeCdCancel = @(((Read-Pj 'Video_004').clips | Where-Object { $_.clipId -eq $clipAId }).recordings | Where-Object { -not $_.deletedAt }).Count
    $cdCancelLogBefore = Get-LogCount 'record \u5012\u8ba1\u65f6\u5df2\u53d6\u6d88'
    Send-VkKey 0x56 0x2F $false $true
    $cdShown = (Find-ById 'es-countdown-overlay' 8) -ne $null
    Start-Sleep -Milliseconds 900
    # Cancel immediately WITHOUT screenshot in the 5s window (screenshot encoding previously took ~4s and crossed countdown end)
    Send-VkKey 0x56 0x2F $false $true
    Start-Sleep -Seconds 2
    $cdGone = (Find-ById 'es-countdown-overlay' 2) -eq $null
    $cdCancelLogged = ((Get-LogCount 'record \u5012\u8ba1\u65f6\u5df2\u53d6\u6d88') -gt $cdCancelLogBefore)
    $recCountAfterCancel = @(((Read-Pj 'Video_004').clips | Where-Object { $_.clipId -eq $clipAId }).recordings | Where-Object { -not $_.deletedAt }).Count
    Add-Result 'V key starts 5s countdown and second V during countdown cancels it (no recording saved)' ($cdShown -and $cdGone -and $cdCancelLogged -and $recCountAfterCancel -eq $recsBeforeCdCancel) ("countdownShown=$cdShown goneAfterCancel=$cdGone cancelLogged=$cdCancelLogged recsBefore=$recsBeforeCdCancel after=$recCountAfterCancel")

    # Recording #1 full V cycle
    $recSaveBefore1 = Get-LogCount 'record .*recordingId=.*sr=48000'
    Send-VkKey 0x56 0x2F $false $true
    $recLive1 = Find-ById 'es-recording-indicator' 18
    Start-Sleep -Seconds 2.8
    $capTrueLogged = (Get-LogCount 'recording-capture=true') -gt 0
    # Also capture countdown screenshot here? Recording live shot after stopping? Keep live shot but don't use timing-sensitive thresholds on dur exactness
    Shot '08-v-recording-live-level.png'
    Send-VkKey 0x56 0x2F $false $true
    Wait-LogCount 'record .*recordingId=.*sr=48000' $recSaveBefore1 35 | Out-Null
    Start-Sleep -Seconds 3
    $clipARec1 = Read-Pj 'Video_004' | Select-Object -ExpandProperty clips | Where-Object { $_.clipId -eq $clipAId }
    $validRecs1 = @($clipARec1.recordings | Where-Object { -not $_.deletedAt })
    $r1 = $validRecs1 | Select-Object -Last 1
    $r1FileOk = ($r1 -and (Test-Path (Join-Path $v4Dir $r1.relPath)))
    Add-Result 'Full V recording cycle saves real 48k WAV file as Recording version' ($recLive1 -ne $null -and $capTrueLogged -and $r1FileOk -and $r1.durationSec -gt 1.5 -and $r1.sampleRate -eq 48000) ("liveUI=" + ($recLive1 -ne $null) + " capMutedOrig=$capTrueLogged count=" + $validRecs1.Count + " dur=" + $r1.durationSec + " sr=" + $r1.sampleRate)
    $r1Id = $r1.recordingId
    $r1Hash0 = if ($r1FileOk) { Sha256 (Join-Path $v4Dir $r1.relPath) } else { 'none' }

    # Recording #2 via V -> Stop button
    $recSaveCountBefore2 = Get-LogCount 'record .*recordingId=.*sr=48000'
    Send-VkKey 0x56 0x2F $false $true
    $cdShotEl = Find-ById 'es-countdown-overlay' 4
    if ($cdShotEl) { Shot '07-v-countdown-ring.png' }
    $recLive2 = Find-ById 'es-recording-indicator' 18
    Start-Sleep -Seconds 3.0
    Invoke-ById 'es-btn-stop-recording' 5 | Out-Null
    Wait-LogCount 'record .*recordingId=.*sr=48000' $recSaveCountBefore2 35 | Out-Null
    Start-Sleep -Seconds 3
    $clipARec2 = Read-Pj 'Video_004' | Select-Object -ExpandProperty clips | Where-Object { $_.clipId -eq $clipAId }
    $validRecs2 = @($clipARec2.recordings | Where-Object { -not $_.deletedAt })
    $r1HashAfter2 = Sha256 (Join-Path $v4Dir $r1.relPath)
    Add-Result 'Second V recording creates Recording_02 without overwriting Recording_01' ($validRecs2.Count -ge 2 -and $r1Hash0 -eq $r1HashAfter2) ("count=" + $validRecs2.Count + " rec1Unchanged=" + ($r1Hash0 -eq $r1HashAfter2))

    # Compare original vs recording
    Invoke-ById 'es-voice-original' 8 | Out-Null
    Start-Sleep -Seconds 3.2
    $telCmpOrig = Parse-Tel (Get-LastTelemetry "mode=clip .*voiceSource=original")
    Add-Result 'Original Voice compare: plays original + bg, pauses personal recording, mutes video audio' ($telCmpOrig.Count -gt 0 -and $telCmpOrig['videoMuted'] -eq 'true' -and $telCmpOrig['bgPaused'] -eq 'false' -and $telCmpOrig['voicePaused'] -eq 'false' -and $telCmpOrig['recPaused'] -eq 'true' -and [double]$telCmpOrig['voiceAdv'] -gt 1.0 -and [double]$telCmpOrig['recAdv'] -lt 0.1) (Get-LastTelemetry "mode=clip .*voiceSource=original")

    Invoke-ById "es-voice-rec-$r1Id" 8 | Out-Null
    Start-Sleep -Seconds 3.2
    $telCmpRec = Parse-Tel (Get-LastTelemetry "mode=clip .*voiceSource=$r1Id")
    Add-Result 'Personal Recording compare: plays recording + bg, pauses original voice (zero overlap)' ($telCmpRec.Count -gt 0 -and $telCmpRec['videoMuted'] -eq 'true' -and $telCmpRec['bgPaused'] -eq 'false' -and $telCmpRec['voicePaused'] -eq 'true' -and $telCmpRec['recPaused'] -eq 'false' -and [double]$telCmpRec['bgAdv'] -gt 1.0 -and [double]$telCmpRec['recAdv'] -gt 1.0 -and [double]$telCmpRec['voiceAdv'] -lt 0.1) (Get-LastTelemetry "mode=clip .*voiceSource=$r1Id")
    Shot '09-compare-recording-vs-original-no-overlap.png'

    $recWave = Find-ById "es-wave-rec-$r1Id" 6
    $recWaveName = if ($recWave) { $recWave.Current.Name } else { '' }
    Add-Result 'Personal recording track shows real waveform peaks' ($recWaveName -match 'peaksReady=true') $recWaveName

    # Ctrl+ArrowDown cycles voice tracks
    $voiceLogBefore = Get-LogCount 'playback .*voiceSource='
    Send-CtrlCombo 0x28 0x50 $true $true
    Start-Sleep -Seconds 2
    $voiceLogAfter = Get-LogCount 'playback .*voiceSource='
    $lastVoiceLog = Get-LastLogLine 'playback .*voiceSource='
    Add-Result 'Ctrl+ArrowDown cycles human voice tracks via shared playback logic (never background)' ($voiceLogAfter -gt $voiceLogBefore -and $lastVoiceLog -notmatch 'voiceSource=background') $lastVoiceLog

    # Auto-pause at clip end
    $apBaseCount = Get-LogCount 'endSec=322.500'
    Invoke-ById 'es-voice-original' 8 | Out-Null
    $apNewLogged = Wait-LogCount 'endSec=322.500' $apBaseCount 18
    Start-Sleep -Seconds 1
    $apLog = Get-LastLogLine 'endSec=322.500'
    $apOk = ($apNewLogged -and ($apLog -match 't=322\.'))
    Add-Result 'Clip follow auto-pauses at clip endpoint (322.5s) without playing past it' $apOk $apLog

    # Exit clip while paused at clip end -> position preserved -> Space continues outside clips past 328
    Invoke-ById 'es-btn-exit-clip' 5 | Out-Null
    Start-Sleep -Seconds 1.5
    $exitLog = Get-LastLogLine 'position='
    $badgeExit = Get-NameOf 'es-play-mode-badge'
    $posExitVal = [double]([regex]::Match($exitLog, 'position=([0-9.]+)').Groups[1].Value)
    Add-Result 'Exit Clip button preserves position at clip end, restores Full Video mode & original mix' ($badgeExit -match $FULL_MODE_RE -and $posExitVal -gt 322.3 -and $posExitVal -lt 323.2 -and $exitLog -match 'videoMuted=false' -and $exitLog -match 'bgPaused=true' -and $exitLog -match 'voicePaused=true') $exitLog

    Send-VkKey 0x20 0x39 $false $true
    Start-Sleep -Seconds 9
    $telAfterExitPlay = Parse-Tel (Get-LastTelemetry 'mode=full')
    $tAfterExitPlay = if ($telAfterExitPlay.ContainsKey('t')) { [double]$telAfterExitPlay['t'] } else { 0 }
    Add-Result 'After exit, Space resumes original mix playback through other clips and separation boundary' ($tAfterExitPlay -gt 328.3 -and $telAfterExitPlay['videoMuted'] -eq 'false' -and $telAfterExitPlay['bgPaused'] -eq 'true' -and $telAfterExitPlay['voicePaused'] -eq 'true') (Get-LastTelemetry 'mode=full')

    # Switch to other clips via chips
    Invoke-ById "es-clip-chip-$clipBId" 5 | Out-Null
    Start-Sleep -Seconds 2.5
    $enterBLog = Get-LastLogLine "clipId=$clipBId"
    Invoke-ById "es-clip-chip-$clipAId" 5 | Out-Null
    Start-Sleep -Seconds 2.5
    $reEnterALog = Get-LastLogLine "clipId=$clipAId"
    Add-Result 'Clicking other clip tracks switches into new clip and plays from its start' ($enterBLog -match 'start=323.000' -and $reEnterALog -match "clipId=$clipAId.*start=316.500") ("B: " + $enterBLog.Substring([math]::Max(0, $enterBLog.Length - 65)) + " | A: " + $reEnterALog.Substring([math]::Max(0, $reEnterALog.Length - 65)))
    Shot '10-reenter-other-clip-from-start.png'

    # Exit mid-play -> continues playing
    Invoke-ById 'es-btn-exit-clip' 5 | Out-Null
    Start-Sleep -Seconds 3.5
    $exitMidLog = Get-LastLogLine 'position='
    $telMidExit = Parse-Tel (Get-LastTelemetry 'mode=full')
    $tMidAdv = if ($telMidExit.ContainsKey('videoAdv')) { [double]$telMidExit['videoAdv'] } else { 0 }
    Add-Result 'Exit mid-playback keeps current position and keeps playing on unmodified original mix' (($exitMidLog -match 'playing=true') -and $exitMidLog -match 'videoMuted=false' -and $tMidAdv -gt 1.5) ($exitMidLog + ' | telAdv=' + $tMidAdv)

    # Delete voice group non-destructive + Ctrl+Z undo on Clip B
    Invoke-ById "es-clip-chip-$clipBId" 5 | Out-Null
    Start-Sleep -Seconds 1.5
    Invoke-ById 'es-btn-exit-clip' 5 | Out-Null
    Start-Sleep -Seconds 1
    Send-VkKey 0x2E 0x53 $true $true
    Start-Sleep -Seconds 2.5
    $pjDelVG = Read-Pj 'Video_004'
    $clipBDelVG = $pjDelVG.clips | Where-Object { $_.clipId -eq $clipBId }
    $bgLockedKept = @($pjDelVG.tracks | Where-Object { $_.kind -eq 'background' -and $_.locked }).Count -gt 0
    Send-CtrlCombo 0x5A 0x2C $false $true
    Start-Sleep -Seconds 2.5
    $pjUndoVG = Read-Pj 'Video_004'
    $clipBUndoVG = $pjUndoVG.clips | Where-Object { $_.clipId -eq $clipBId }
    $subVgDel = ($null -ne $clipBDelVG) -and ($clipBDelVG.voiceGroupDeleted -eq $true)
    $subBgKept = ($bgLockedKept -eq $true)
    $subVgRestored = ($null -ne $clipBUndoVG) -and ($clipBUndoVG.voiceGroupDeleted -eq $false)
    Add-Result 'Delete key non-destructively removes voice group (background locked kept) and Ctrl+Z restores' ($subVgDel -and $subBgKept -and $subVgRestored) ("vgDeleted=$subVgDel bgLocked=$subBgKept restoredBool=$subVgRestored rawRestored=" + $clipBUndoVG.voiceGroupDeleted)

    # Clean up extra throwaway clips (keep only Clip A & Clip B)
    $extraClips = @((Read-Pj 'Video_004').clips | Where-Object { $_.clipId -ne $clipAId -and $_.clipId -ne $clipBId })
    foreach ($ec in $extraClips) {
      Invoke-ById "es-clip-chip-$($ec.clipId)" 5 | Out-Null
      Start-Sleep -Milliseconds 800
      Invoke-ById 'es-btn-exit-clip' 3 | Out-Null
      Invoke-ById 'es-btn-delete-clip' 5 | Out-Null
      Start-Sleep -Milliseconds 400
      Invoke-ById 'es-btn-delete-clip' 5 | Out-Null
      Start-Sleep -Seconds 1.5
    }
    $exitLeft = Find-ById 'es-btn-exit-clip' 2
    if ($exitLeft) { Invoke-El $exitLeft | Out-Null }
    Start-Sleep -Seconds 1
    $finalPjClean = Read-Pj 'Video_004'
    Add-Result 'Clean clip list preserved and Video_004 943 subtitles hash untouched' (@($finalPjClean.clips).Count -eq 2 -and $v4SrtHash0 -eq (Sha256 (Join-Path $v4Dir 'subtitles\subtitles.srt'))) ("remainingClips=" + @($finalPjClean.clips).Count + " subsHashSame=" + ($v4SrtHash0 -eq (Sha256 (Join-Path $v4Dir 'subtitles\subtitles.srt'))))
  }

  $v4Mp4Hash1 = Sha256 (Join-Path $v4Dir 'source\original_video.mp4')
  Add-Result 'Video_004 original video SHA-256 unchanged' ($v4Mp4Hash0 -eq $v4Mp4Hash1) ("mp4Same=" + ($v4Mp4Hash0 -eq $v4Mp4Hash1))

  # Restart recovery check
  $procR = Get-Process english-shadow -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if ($procR) { $null = $procR.CloseMainWindow() }
  Start-Sleep -Seconds 7
  Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
  Start-Sleep -Seconds 2
  Start-Process -FilePath $ExePath -ArgumentList '--webview-safe-mode' | Out-Null
  Start-Sleep -Seconds 13
  Set-UsKeyboardLayout

  $badgeRestart = Get-NameOf 'es-play-mode-badge'
  $pjRestart = Read-Pj 'Video_004'
  $r1WaveCached = Find-ById "es-wave-rec-$r1Id" 8
  $r1WaveNameRestart = if ($r1WaveCached) { $r1WaveCached.Current.Name } else { '' }
  Add-Result 'App restart preserves clips and recordings, defaults to Full Video mode, loads waveforms and 943 subtitles' ($badgeRestart -match $FULL_MODE_RE -and @($pjRestart.clips).Count -eq 2 -and $pjRestart.subtitles.cueCount -eq 943 -and $r1WaveNameRestart -match 'peaksReady=true') ("badge='$badgeRestart' clips=" + @($pjRestart.clips).Count + " recWave='$r1WaveNameRestart' subs=" + $pjRestart.subtitles.cueCount)
  Shot '11-restart-full-mode-clips-preserved.png'
}
catch {
  Add-Result 'Script unhandled exception' $false ($_.Exception.Message + ' line=' + $_.InvocationInfo.ScriptLineNumber)
}
finally {
  $pC = Get-Process english-shadow -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if ($pC) { $null = $pC.CloseMainWindow() }
  Start-Sleep -Seconds 7
  Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
  Start-Sleep -Seconds 2

  $orphans = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'sidecar\.py|separation_worker\.py' })
  Add-Result 'Zero orphan Python sidecar / separation worker processes after closing app' ($orphans.Count -eq 0) ("orphans=" + $orphans.Count)

  if ($script:tempFolderName) {
    try {
      $v4IdForRestore = (Read-Pj 'Video_004').projectId
      $cleanLibScript = Join-Path $env:TEMP ('es_clean_temp_lib_' + $PID + '.py')
      $py = @"
import json
lib_p = r'$($LibDir)\library.json'
settings_p = r'$($libRootDir)\settings.json'
folder = '$($script:tempFolderName)'
with open(lib_p, 'r', encoding='utf-8') as f: lib = json.load(f)
lib['projects'] = [p for p in lib['projects'] if p.get('folderName') != folder]
with open(lib_p, 'w', encoding='utf-8') as f: json.dump(lib, f, ensure_ascii=False, indent=2)
with open(settings_p, 'r', encoding='utf-8') as f: st = json.load(f)
st['lastProjectId'] = '$($v4IdForRestore)'
with open(settings_p, 'w', encoding='utf-8') as f: json.dump(st, f, ensure_ascii=False, indent=2)
"@
      Set-Content -Path $cleanLibScript -Value $py -Encoding ASCII
      python $cleanLibScript 2>&1 | Out-Null
      Remove-Item $cleanLibScript -Force -ErrorAction SilentlyContinue

      $tmpProjDir = Join-Path $LibDir $script:tempFolderName
      if (Test-Path $tmpProjDir) {
        [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($tmpProjDir, [Microsoft.VisualBasic.FileIO.UIOption]::OnlyErrorDialogs, [Microsoft.VisualBasic.FileIO.RecycleOption]::SendToRecycleBin)
      }
      Write-Output "Cleaned disposable temp project $script:tempFolderName to Recycle Bin"
    } catch {
      Write-Output ("Cleanup warning: " + $_.Exception.Message)
    }
  }
  if (Test-Path $TempSpeechMp4) {
    [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($TempSpeechMp4, [Microsoft.VisualBasic.FileIO.UIOption]::OnlyErrorDialogs, [Microsoft.VisualBasic.FileIO.RecycleOption]::SendToRecycleBin)
  }

  $v4SrtFinalHash = Sha256 (Join-Path $v4Dir 'subtitles\subtitles.srt')
  $libAfterClean = Get-Content (Join-Path $LibDir 'library.json') -Raw -Encoding UTF8 | ConvertFrom-Json
  $finalFolders = @($libAfterClean.projects | ForEach-Object { $_.folderName }) -join ','
  Add-Result 'Disposable test project removed cleanly; user library restored to original 3 projects' (($libAfterClean.projects.Count -eq 3) -and ($v4SrtFinalHash -eq $v4SrtHash0)) ("library=$finalFolders count=" + $libAfterClean.projects.Count + " v4SrtUntouched=" + ($v4SrtFinalHash -eq $v4SrtHash0))

  $pass = @($results | Where-Object { $_.ok }).Count
  $fail = @($results | Where-Object { -not $_.ok }).Count
  Write-Output ""
  Write-Output ("FINAL SUMMARY: PASS=$pass FAIL=$fail TOTAL=" + $results.Count)
  $outObj = [pscustomobject]@{ timestamp = (Get-Date -Format o); pass = $pass; fail = $fail; results = $results }
  [System.IO.File]::WriteAllText((Join-Path $EvDir 'e2e-results.json'), ($outObj | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding $false))
}
