# Cleanup test library: keep Video_004, send Video_001 / Video_003 / backup to Recycle Bin.
# ASCII-only content on purpose (PowerShell 5.1 reads .ps1 as ANSI otherwise).
#
# Safety rules (abort on violation, nothing is deleted):
#  - kept project must be intact
#  - library targets must be byte-size duplicates of the kept copy
#  - backup directory must contain ONLY known synthetic test videos

$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName Microsoft.VisualBasic

$base = Join-Path $env:LOCALAPPDATA 'EnglishShadow'
$lib = Join-Path $base 'Library'
$keep = Join-Path $lib 'Video_004'
$keepFile = Join-Path $keep 'source\original_video.mp4'
$syntheticSizes = @(417943, 25329216)

Get-Process -Name 'english-shadow' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2

if (-not (Test-Path (Join-Path $keep 'project.json'))) {
  Write-Host 'ABORT: kept project.json missing, nothing deleted'
  exit 1
}
if (-not (Test-Path $keepFile)) {
  Write-Host 'ABORT: kept source video missing, nothing deleted'
  exit 1
}
$keepSize = (Get-Item $keepFile).Length
Write-Host ("keep OK: Video_004 source = {0} bytes" -f $keepSize)

$libTargets = @((Join-Path $lib 'Video_001'), (Join-Path $lib 'Video_003'))
$bakTargets = @((Join-Path $base 'Library.bak-20261223-202954'))

foreach ($t in $libTargets) {
  if (-not (Test-Path $t)) { continue }
  $v = Join-Path $t 'source\original_video.mp4'
  if (Test-Path $v) {
    $sz = (Get-Item $v).Length
    if ($sz -ne $keepSize) {
      Write-Host ("ABORT: {0} is not a duplicate of the kept copy ({1} vs {2})" -f $t, $sz, $keepSize)
      exit 1
    }
  }
}
Write-Host 'check 1 passed: library targets are duplicates of the kept copy'

foreach ($t in $bakTargets) {
  if (-not (Test-Path $t)) { continue }
  $videos = Get-ChildItem -Path $t -Recurse -Filter 'original_video.mp4' -File -ErrorAction SilentlyContinue
  foreach ($v in $videos) {
    if ($syntheticSizes -notcontains $v.Length) {
      Write-Host ("ABORT: backup contains a non-synthetic video: {0} ({1} bytes)" -f $v.FullName, $v.Length)
      exit 1
    }
  }
}
Write-Host 'check 2 passed: backup contains only synthetic test videos'

$all = $libTargets + $bakTargets
foreach ($t in $all) {
  if (-not (Test-Path $t)) {
    Write-Host ("skip (not found): {0}" -f $t)
    continue
  }
  $sz = [math]::Round((Get-ChildItem $t -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum / 1GB, 2)
  try {
    [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($t, 'OnlyErrorDialogs', 'SendToRecycleBin')
    Write-Host ("recycled: {0} ({1} GB)" -f $t, $sz)
  } catch {
    Write-Host ("FAILED: {0} :: {1}" -f $t, $_.Exception.Message)
  }
}

Write-Host ''
Write-Host '--- library now ---'
Get-ChildItem $lib | Select-Object -ExpandProperty Name | ForEach-Object { Write-Host "  $_" }
Write-Host '--- app data dir ---'
Get-ChildItem $base | Select-Object -ExpandProperty Name | ForEach-Object { Write-Host "  $_" }
