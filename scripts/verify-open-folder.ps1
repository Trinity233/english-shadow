# Verify "open folder" now uses the opener plugin and brings Explorer to front.
# ASCII-only content on purpose.

$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$root    = '<USERPROFILE>\WorkBuddy\2026-12-23-18-32-01\english-shadow'
$exe     = Join-Path $root 'src-tauri\target\debug\english-shadow.exe'
$appData = Join-Path $env:LOCALAPPDATA 'EnglishShadow'
$logFile = Join-Path $appData 'logs\app.log'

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

function Invoke-ById($automationId, $timeoutSec = 12) {
  $deadline = (Get-Date).AddSeconds($timeoutSec)
  while ((Get-Date) -lt $deadline) {
    $app = Get-AppElement
    if ($app) {
      $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $automationId)
      $el = $app.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
      if ($el) {
        $pattern = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
          $pattern.Invoke()
          return $true
        }
        return $false
      }
    }
    Start-Sleep -Milliseconds 400
  }
  return $false
}

Get-Process -Name 'english-shadow' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
if (Test-Path $logFile) { Remove-Item $logFile -Force }

$proc = Start-Process -FilePath $exe -ArgumentList '--webview-safe-mode' -PassThru
Start-Sleep -Seconds 5
if (-not (Get-AppProcess)) { Write-Host '[FAIL] app did not start'; exit 1 }

$openedSettings = Invoke-ById 'es-btn-settings' 15
Write-Host ("[{0}] settings opened" -f $(if ($openedSettings) { 'PASS' } else { 'FAIL' }))
Start-Sleep -Milliseconds 800

$tab = Invoke-ById 'es-tab-storage' 10
Write-Host ("[{0}] storage tab selected" -f $(if ($tab) { 'PASS' } else { 'FAIL' }))
Start-Sleep -Milliseconds 800

$before = @(Get-Process explorer -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -ne '' } | Select-Object -ExpandProperty MainWindowTitle)

$clicked = Invoke-ById 'es-btn-open-library' 10
Write-Host ("[{0}] open-library button clicked" -f $(if ($clicked) { 'PASS' } else { 'FAIL' }))

$logged = Wait-Log 'open_in_explorer' 15
Write-Host ("[{0}] open_in_explorer logged" -f $(if ($logged) { 'PASS' } else { 'FAIL' }))

Start-Sleep -Seconds 2
$after = @(Get-Process explorer -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -ne '' } | Select-Object -ExpandProperty MainWindowTitle)
Write-Host ''
Write-Host '--- explorer windows before ---'
$before | ForEach-Object { Write-Host "  $_" }
Write-Host '--- explorer windows after ---'
$after | ForEach-Object { Write-Host "  $_" }

$newWindow = $after | Where-Object { $before -notcontains $_ }
Write-Host ''
Write-Host ("[{0}] new explorer window appeared" -f $(if ($newWindow) { 'PASS' } else { 'FAIL' }))

Write-Host ''
Write-Host '---------------- LOG (last 10 lines) ----------------'
if (Test-Path $logFile) { Get-Content $logFile -Tail 10 }
