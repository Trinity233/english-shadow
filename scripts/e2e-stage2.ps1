# Stage 2 end-to-end test: transcribe -> verify files -> restart recovery
# ASCII only: PowerShell 5.1 parses .ps1 as ANSI and corrupts non-ASCII text.

$ErrorActionPreference = 'Stop'
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force

$Root = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow'
$Exe = Join-Path $Root 'src-tauri\target\debug\english-shadow.exe'
$Evidence = Join-Path $Root 'docs\stage2-evidence'
$LogFile = "$env:LOCALAPPDATA\EnglishShadow\logs\app.log"
$Lib = "$env:LOCALAPPDATA\EnglishShadow\Library"
$Proj = Join-Path $Lib 'Video_004'

if (-not (Test-Path $Evidence)) { New-Item -ItemType Directory -Path $Evidence -Force | Out-Null }

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32S2 {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
}
"@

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
  } catch { return $false }
}

function Count-ById($automationId) {
  $app = Get-App
  if (-not $app) { return 0 }
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $automationId)
  $all = $app.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
  if ($all) { return $all.Count } else { return 0 }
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

# ---------- 0. cleanup ----------
Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
if (Test-Path $LogFile) { Remove-Item $LogFile -Force }

if (Test-Path $Proj) {
  # Reset subtitle state via the Python helper.
  # PowerShell's Set-Content -Encoding UTF8 writes a BOM and Rust's serde_json
  # rejects it, which made the project unreadable during stage 2 testing.
  python (Join-Path $Root 'scripts\reset-subtitles.py') $Proj
  Write-Output 'cleared old subtitle files (video kept)'
}

# ---------- 1. start ----------
Write-Output '=== start app ==='
$p = Start-Process -FilePath $Exe -ArgumentList '--webview-safe-mode' -PassThru
$ok = Wait-Log 'app start version=' 40
Add-Result 'app started' $ok 'log: app start'
Start-Sleep -Seconds 6
$app = Get-App
if ($app) { [Win32S2]::SetForegroundWindow([IntPtr]$app.Current.NativeWindowHandle) | Out-Null }
Start-Sleep -Seconds 2
Shot '01-started.png'

# ---------- 2. AI runtime ----------
Write-Output '=== check AI runtime ==='
$aiOk = Wait-Log 'sidecar ready' 30
Add-Result 'AI sidecar ready' $aiOk 'log: sidecar ready'

# ---------- 3. trigger transcription ----------
Write-Output '=== subtitle state ==='
$btn = Find-ById 'es-btn-transcribe' 15
if (-not $btn) {
  Add-Result 'found start button' $false 'AutomationId es-btn-transcribe not found'
} else {
  Add-Result 'found start button' $true 'AutomationId es-btn-transcribe'
  Invoke-ById 'es-btn-transcribe' 5 | Out-Null
  Start-Sleep -Seconds 4
  Shot '02-transcribing.png'

  $ok = Wait-Log 'transcribe .* project=' 1500
  Add-Result 'transcription finished' $ok 'log: transcribe complete'
  Start-Sleep -Seconds 4
  Shot '03-subtitles-ready.png'
}

# ---------- 4. verify artifacts ----------
Write-Output '=== verify subtitle files ==='
$srt = Join-Path $Proj 'subtitles\subtitles.srt'
$vtt = Join-Path $Proj 'subtitles\subtitles.vtt'
$json = Join-Path $Proj 'subtitles\subtitles.json'
Add-Result 'SRT written' (Test-Path $srt) $srt
Add-Result 'VTT written' (Test-Path $vtt) $vtt
Add-Result 'JSON written' (Test-Path $json) $json

if (Test-Path $srt) {
  $content = Get-Content $srt -Raw
  $arrow = ([regex]::Matches($content, '-->')).Count
  Add-Result 'SRT has timecodes' ($arrow -gt 0) ("timecodes={0}" -f $arrow)
  $lines = $content -split "`r?`n"
  $head = ($lines[0..([Math]::Min(5, $lines.Length - 1))]) -join ' | '
  Write-Output ("  SRT head: {0}" -f $head)
}

if (Test-Path $json) {
  $doc = Get-Content $json -Raw | ConvertFrom-Json
  Add-Result 'cue count > 0' ($doc.cues.Count -gt 0) ("cues={0}" -f $doc.cues.Count)
  $withWords = 0
  $estimated = 0
  foreach ($c in $doc.cues) {
    if ($c.words -and $c.words.Count -gt 0) {
      $withWords++
      foreach ($w in $c.words) { if ($w.estimated -eq $true) { $estimated++ } }
    }
  }
  Add-Result 'has word timestamps' ($withWords -gt 0) ("cues with words={0}/{1}" -f $withWords, $doc.cues.Count)
  Write-Output ("  estimated words: {0}" -f $estimated)
  Add-Result 'engine recorded' ($doc.engine -eq 'faster-whisper') ("engine={0} model={1} lang={2}" -f $doc.engine, $doc.model, $doc.language)
}

$projFile = Join-Path $Proj 'project.json'
if (Test-Path $projFile) {
  $pd = Get-Content $projFile -Raw | ConvertFrom-Json
  Add-Result 'project.json has subtitles' ($null -ne $pd.subtitles) ("cueCount={0} wordTimestamps={1}" -f $pd.subtitles.cueCount, $pd.subtitles.wordTimestamps)
  Add-Result 'task status done' ($pd.aiState.subtitleTask.status -eq 'done') ("status={0}" -f $pd.aiState.subtitleTask.status)
}

# ---------- 5. UI list ----------
Write-Output '=== subtitle list in UI ==='
$count = Count-ById 'es-sub-item'
Add-Result 'subtitle list rendered (virtualized)' ($count -gt 0 -and $count -lt 200) ("rendered={0} of 1240 (virtual scroll)" -f $count)
Shot '04-subtitle-list.png'

# ---------- 6. restart recovery ----------
Write-Output '=== restart recovery ==='
Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 3
if (Test-Path $LogFile) { Remove-Item $LogFile -Force }

$p2 = Start-Process -FilePath $Exe -ArgumentList '--webview-safe-mode' -PassThru
$ok = Wait-Log 'open_project' 60
Add-Result 'reopened project after restart' $ok 'log: open_project'
Start-Sleep -Seconds 8

$noRetranscribe = -not (Wait-Log 'transcribe ' 12)
Add-Result 'no re-transcription after restart' $noRetranscribe 'no transcribe log'

$count2 = Count-ById 'es-sub-item'
Add-Result 'subtitle list restored after restart' ($count2 -gt 0 -and $count2 -lt 200) ("rendered={0}" -f $count2)

Shot '05-after-restart.png'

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
if (Test-Path $LogFile) { Get-Content $LogFile -Tail 30 }

Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force
