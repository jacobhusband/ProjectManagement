# Run with pwsh -File tests/test_titleblock_grid.ps1. No AutoCAD installation required.
$ErrorActionPreference = 'Stop'
Add-Type -Path (Join-Path $PSScriptRoot '..\scripts\SheetSetup\TitleblockGrid.cs')

function New-TestGrid([string]$Case) {
    $grid = [Acies.SheetSetup.TitleblockGrid]::new()
    $grid.Add(0,0,0,22)
    $grid.Add(34,0,34,22)
    $grid.Add(0,0,34,0)
    if ($Case -ne 'missing frame') { $grid.Add(34,22,0,22) }
    $xs = @(0.713481,6.24348,6.49348,12.0235,12.2735,17.8035,18.0535,23.5835,23.8335,29.3554)
    if ($Case -eq 'different spacing') { $xs[4] += 0.1 }
    if ($Case -eq 'missing column') { $xs = $xs[0..8] }
    if ($Case -eq 'duplicate') { $xs += 29.3554 }
    if ($Case -eq 'plain border') { $xs = @() }
    foreach ($x in $xs) {
        $bottom = if ($Case -eq 'unequal heights' -and $x -eq $xs[1]) { 1.25 } else { 0.959949 }
        $grid.Add($x,21.5299,$x,$bottom)
    }
    return $grid
}

$match = New-TestGrid 'five bays'
if (!$match.TryMatch() -or $match.Left -ne 0.713481 -or $match.Right -ne 29.3554 -or
    $match.Bottom -ne 0.959949 -or $match.Top -ne 21.5299) { throw 'Incorrect guide bounds' }
foreach ($case in 'missing frame','different spacing','missing column','duplicate','plain border','unequal heights') {
    if ((New-TestGrid $case).TryMatch()) { throw "Unexpected grid match for $case" }
}
Write-Output 'Passed 7 titleblock grid cases.'
