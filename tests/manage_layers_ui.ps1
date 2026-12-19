# Build only the WinForms selection step. No drawings or AutoCAD processes are used.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.Application]::EnableVisualStyles()
$source = Get-Content -LiteralPath (Join-Path $PSScriptRoot '..\scripts\ManageXrefsAndLayersDWGs.ps1') -Raw
$null = [scriptblock]::Create($source)
function Import-DialogSection([string]$Start,[string]$End) {
  $a = $source.IndexOf($Start)
  $b = $source.IndexOf($End,$a)
  if ($a -lt 0 -or $b -le $a) { throw "Missing section $Start" }
  return [scriptblock]::Create($source.Substring($a,$b-$a))
}
. (Import-DialogSection 'function Test-IsProtectedDeleteLayer' 'function Join-ShortList')
. (Import-DialogSection 'function Move-FormToPrimaryScreen' 'function Show-DwgFileSelectionPrompt')
function Show-FormWindow {}
function Set-TextBoxCueBanner {}
$files = @('E1.1.dwg','E2.1.dwg','E2.2.dwg')
$drawings = @{}
$scanFailures = @()
$InitialTab = 'layers'
$sortedRows = @(foreach ($file in $files) {
  $drawings[$file] = @{ IsSelected=$true }
  $name = if ($file -eq 'E2.2.dwg') { 'A02-Roof' } else { 'A01-Floor' }
  [pscustomobject]@{SourceDwg=(Join-Path $PSScriptRoot $file); DrawingKey=$file; IdentityKey="$name.dwg"; Name=$name
    Editable=$true; Status='Not found'; SavedPath="Old CAD\$name.dwg"; NewPath='' }
})
$listedDrawingCount = $notFoundRowCount = 3
$referencedDrawingCount = 0
$allSortedLayers = @('0','A01|A-WALL','A01|REV-CLOUD','Defpoints','E-DEMO','E-LIGHT','E-LIGHT-TEXT','E-POWER','E-REV-CLOUD','E-REV-DELTA','E-TEXT','M-DEMO')
$layersToFreezeSet = [Collections.Generic.HashSet[string]]::new()
$layersToThawSet = [Collections.Generic.HashSet[string]]::new()
$layersToDeleteSet = [Collections.Generic.HashSet[string]]::new()
[void]$layersToFreezeSet.Add('E-REV-DELTA')
[void]$layersToThawSet.Add('E-POWER')
function Capture-Tab([string]$Name) {
  [System.Windows.Forms.Application]::DoEvents()
  if (-not $env:CAD_CAPTURE) { return }
  $bmp = [System.Drawing.Bitmap]::new($form.Width,$form.Height)
  try {
    $form.DrawToBitmap($bmp,[System.Drawing.Rectangle]::new(0,0,$form.Width,$form.Height))
    $bmp.Save((Join-Path $env:CAD_CAPTURE "$Name.png"),[System.Drawing.Imaging.ImageFormat]::Png)
  } finally { $bmp.Dispose() }
}
try {
  . (Import-DialogSection '  # ---- Theme ----' '  Write-Host "PROGRESS: Waiting for Modify')
  $form.Opacity=0
  $form.ShowInTaskbar=$false
  $form.TopMost=$false
  $form.Size=[System.Drawing.Size]::new(1080,700)
  $form.Show()
  if ($tabs.TabPages.Count -ne 2 -or $tabs.SelectedTab -ne $tabLayers) { throw 'Missing layers tab' }
  Capture-Tab 'layers-native'
  if ($listAvailable.Items.Count -ne 10) { throw 'Preset actions were not applied' }
  $txtLayerFilter.Text='cloud'
  if ($listAvailable.Items.Count -ne 2) { throw 'Expected 2 matches' }
  $listAvailable.SetItemChecked(0,$true)
  if ($buckets.Delete.AddButton.Enabled) { throw 'Unprotected XREF layer' }
  $click = [System.Windows.Forms.CheckBox].GetMethod('OnClick',[Reflection.BindingFlags]'NonPublic,Instance')
  [void]$click.Invoke($master,@([EventArgs]::Empty))
  if ($checkedLayers.Count -ne 2) { throw 'Select all shown failed' }
  $buckets.Delete.AddButton.PerformClick()
  if ($layersToDeleteSet.Count -ne 1 -or !$layersToDeleteSet.Contains('E-REV-CLOUD')) { throw 'Incorrect deletion queue' }
  $undo.PerformClick()
  if ($layersToDeleteSet.Count -ne 0) { throw 'Undo failed' }
  $chkHideXrefLayers.Checked=$true
  $listAvailable.SetItemChecked(0,$true)
  $buckets.Freeze.AddButton.PerformClick()
  if ($layersToFreezeSet.Count -ne 2 -or $listAvailable.Items.Count) { throw 'Filtered freeze failed' }
  $buckets.Freeze.List.SelectedIndex=0
  $buckets.Freeze.RemoveButton.PerformClick()
  if ($layersToFreezeSet.Count -ne 1) { throw 'Remove failed' }
  $buckets.Thaw.ClearButton.PerformClick()
  if ($layersToThawSet.Count) { throw 'Clear failed' }
  $allSortedLayers = @(1..2000 | ForEach-Object { 'E-LIGHT-{0:D4}' -f $_ })
  $txtLayerFilter.Text = ''
  & $checkShown $true
  $txtLayerFilter.Text = 'light-09'
  if ($checkedLayers.Count -ne 100 -or $listAvailable.CheckedItems.Count -ne 100) { throw 'Hidden layers stayed selected' }
  $buckets.Thaw.AddButton.PerformClick()
  if ($layersToThawSet.Count -ne 100) { throw 'Unexpected filtered thaw count' }
  $undo.PerformClick()
  if ($layersToThawSet.Count -ne 0) { throw 'Bulk undo failed' }
  $tabs.SelectedTab=$tabXrefs
  Capture-Tab 'xref-native'
  $groupFilter.SelectedIndex=1
  if (@($grid.Rows | Where-Object Visible).Count -ne 2) { throw 'Reference group failed' }
  $first=$grid.Rows[0]
  $second=$grid.Rows[1]
  if ((& $getRowsSharingPath $first).Count -ne 2) { throw 'Expected two hosts' }
  & $setRowNewPath $second 'other.dwg'
  $second.Cells['Include'].Value=$false
  if ($second.Tag.NewPath -or (& $getRowsSharingPath $first).Count -ne 1) { throw 'Scope exclusion failed' }
  $applyButton.PerformClick()
  if ($form.DialogResult -ne 'OK') { throw 'Apply failed' }
  Write-Output 'Native CAD dialog passed'
} finally {
  if ($form) { $form.Dispose() }
}
