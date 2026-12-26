# Prepare clean handoff state for user manual acceptance (pure ASCII)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class HO {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
}
"@
Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 2
Start-Process -FilePath '<USERPROFILE>/WorkBuddy/2026-12-23-18-32-01/english-shadow/src-tauri/target/debug/english-shadow.exe' -ArgumentList '--webview-safe-mode' | Out-Null
Start-Sleep -Seconds 10
$p = Get-Process english-shadow | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
[HO]::SetForegroundWindow($p.MainWindowHandle) | Out-Null
$appEl = [System.Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
function Find-ById($id, $sec=10) {
  $end=(Get-Date).AddSeconds($sec)
  while((Get-Date) -lt $end) {
    $c = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
    $el = $appEl.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $c)
    if ($el) { return $el }
    Start-Sleep -Milliseconds 300
  }
  return $null
}
$projFile = "$env:LOCALAPPDATA\EnglishShadow\Library\Video_004\project.json"
$pj = Get-Content $projFile -Raw -Encoding UTF8 | ConvertFrom-Json
$targetSep = $pj.separation.history | Where-Object { $_.startSec -eq 316.0 -and $_.endSec -eq 328.0 -and $_.provider -eq 'DmlExecutionProvider' } | Select-Object -First 1
$suffix = $targetSep.sepId.Substring($targetSep.sepId.Length - 6)
Write-Output ("Switching active separation to " + $targetSep.sepId + " suffix=" + $suffix)

$sel = Find-ById 'es-sep-version' 10
$ecp = $sel.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
$ecp.Expand(); Start-Sleep -Milliseconds 600
$cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::ListItem)
$items = $sel.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
foreach ($it in $items) {
  if ($it.Current.Name -and $it.Current.Name.Contains($suffix)) {
    $it.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
    break
  }
}
Start-Sleep -Seconds 2
try { if ($ecp.Current.ExpandCollapseState -eq 1) { $ecp.Collapse() } } catch {}

# Reset background gain to 0 dB via RangeValuePattern
$g = Find-ById 'es-gain-bg' 10
if ($g) {
  $g.GetCurrentPattern([System.Windows.Automation.RangeValuePattern]::Pattern).SetValue(0.0)
  $bs = Find-ById 'es-btn-separate' 5
  if ($bs) { $bs.SetFocus() }
}
Start-Sleep -Seconds 3

# Capture handoff screenshot
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms
$b = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height)
$gr = [System.Drawing.Graphics]::FromImage($bmp)
$gr.CopyFromScreen($b.Left, $b.Top, 0, 0, $bmp.Size)
$bmp.Save('<USERPROFILE>/WorkBuddy/2026-12-23-18-32-01/english-shadow/docs/stage3-evidence/14-handoff-ready.png', [System.Drawing.Imaging.ImageFormat]::Png)
$gr.Dispose(); $bmp.Dispose()

$p.CloseMainWindow() | Out-Null
Start-Sleep -Seconds 6
Get-Process english-shadow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

$pj2 = Get-Content $projFile -Raw -Encoding UTF8 | ConvertFrom-Json
$bt = $pj2.tracks | Where-Object { $_.kind -eq 'background' }
Write-Output ("Final handoff state: status=" + $pj2.separation.status + " provider=" + $pj2.separation.provider + " range=" + $pj2.separation.rangeStartSec + "~" + $pj2.separation.rangeEndSec + " bgGain=" + $bt.gainDb + " bgLocked=" + $bt.locked)
