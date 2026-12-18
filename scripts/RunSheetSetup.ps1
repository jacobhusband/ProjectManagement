param(
  [string]$PlanJsonPath = "",
  [string]$ResultJsonPath = "",
  [string]$BatchPlanJsonPath = "",
  [string]$BatchResultJsonPath = "",
  [string]$AcadCore = ""
)

$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "AutoCadDiscovery.ps1")

$isBatchMode = -not [string]::IsNullOrWhiteSpace($BatchPlanJsonPath)
if ($isBatchMode) {
  if (-not (Test-Path -LiteralPath $BatchPlanJsonPath)) {
    Write-Host "PROGRESS: ERROR: Batch plan JSON not found: $BatchPlanJsonPath"
    exit 2
  }
  if ([string]::IsNullOrWhiteSpace($BatchResultJsonPath)) {
    Write-Host "PROGRESS: ERROR: BatchResultJsonPath is required for batch mode."
    exit 2
  }
}
else {
  if (-not $PlanJsonPath -or -not (Test-Path -LiteralPath $PlanJsonPath)) {
    Write-Host "PROGRESS: ERROR: Plan JSON not found: $PlanJsonPath"
    exit 2
  }
  $plan = Get-Content -LiteralPath $PlanJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json
  $targetDwg = [string]$plan.targetDwg
  if (-not $targetDwg -or -not (Test-Path -LiteralPath $targetDwg)) {
    Write-Host "PROGRESS: ERROR: Target DWG not found: $targetDwg"
    exit 3
  }
}

$corePath = $AcadCore
$coreYear = 0
if (-not $corePath -or -not (Test-Path -LiteralPath $corePath)) {
  $found = @(Find-AcadCoreConsole)
  if ($found.Count -eq 0) {
    Write-Host "PROGRESS: ERROR: AutoCAD Core Console (accoreconsole.exe) not found."
    exit 4
  }
  $corePath = $found[0].Path
  $coreYear = [int]$found[0].Year
} elseif ($corePath -match "AutoCAD(?:\s+[A-Za-z]+)*\s+(20\d{2})(?!\d)") {
  $coreYear = [int]$Matches[1]
}

$tfm = "net8.0-windows"
try {
  $ver = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($corePath)
  if ($ver -and $ver.FileMajorPart -gt 0) {
    $tfm = if ($ver.FileMajorPart -ge 25) { "net8.0-windows" } else { "net48" }
  } elseif ($coreYear -gt 0) {
    $tfm = if ($coreYear -ge 2025) { "net8.0-windows" } else { "net48" }
  }
} catch {
  if ($coreYear -gt 0) {
    $tfm = if ($coreYear -ge 2025) { "net8.0-windows" } else { "net48" }
  }
}
$dllPath = Join-Path $PSScriptRoot "SheetSetup-bin\$tfm\SheetSetup.dll"
if (-not (Test-Path -LiteralPath $dllPath)) {
  Write-Host "PROGRESS: ERROR: SheetSetup.dll not found at $dllPath. Build scripts/SheetSetup/SheetSetup.csproj first."
  exit 5
}

$workDir = Join-Path ([System.IO.Path]::GetTempPath()) ("acies-sheetsetup-" + [System.Guid]::NewGuid().ToString("N").Substring(0, 10))
New-Item -ItemType Directory -Path $workDir -Force | Out-Null

try {
  $stagedDll = Join-Path $workDir "SheetSetup.dll"
  Copy-Item -LiteralPath $dllPath -Destination $stagedDll -Force
  $dllEsc = $stagedDll -replace '\\', '/'

  $scrPath = Join-Path $workDir "run_sheet_setup.scr"
  $scrLines = Get-AcadTrustedLoadScriptLines -LoadLines @("(command `"_.NETLOAD`" `"$dllEsc`")")
  if ($isBatchMode) {
    $scrLines += "ACIESSHEETSETUPBATCH"
    $scrLines += "_.QUIT"
    $scrLines += "_Y"
    Set-Content -Path $scrPath -Value $scrLines -Encoding ASCII

    $readyPath = "$BatchResultJsonPath.ready"
    if (Test-Path -LiteralPath $readyPath) { Remove-Item -LiteralPath $readyPath -Force }
    if (Test-Path -LiteralPath $BatchResultJsonPath) { Remove-Item -LiteralPath $BatchResultJsonPath -Force }

    $prevBatchPlan = $env:ACIES_SHEET_SETUP_BATCH_PLAN
    $prevBatchRes = $env:ACIES_SHEET_SETUP_BATCH_RESULT
    $env:ACIES_SHEET_SETUP_BATCH_PLAN = $BatchPlanJsonPath
    $env:ACIES_SHEET_SETUP_BATCH_RESULT = $BatchResultJsonPath
    try {
      $out = Invoke-WithAcadIsolation { param($profileName, $profileDir)
        & $corePath /s $scrPath /l en-US /isolate $profileName $profileDir 2>&1
      }
    } finally {
      $env:ACIES_SHEET_SETUP_BATCH_PLAN = $prevBatchPlan
      $env:ACIES_SHEET_SETUP_BATCH_RESULT = $prevBatchRes
    }

    $cleanLines = @()
    foreach ($line in $out) {
      $text = ([string]$line) -replace "`0", ""
      if ($text.Trim()) {
        $cleanLines += $text.TrimEnd()
        if ($text -match "PROGRESS:|ACIES_SHEET_SETUP_OK:") {
          Write-Host $text.Trim()
        }
      }
    }

    if (-not (Test-Path -LiteralPath $readyPath) -or -not (Test-Path -LiteralPath $BatchResultJsonPath)) {
      Write-AcadOutputTail -Label "SheetSetupBatch" -Lines $cleanLines -Count 15
      Write-Host "PROGRESS: ERROR: Batch SheetSetup did not produce a ready marker."
      exit 6
    }
    exit 0
  }

  $scrLines += "ACIESSHEETSETUP"
  $scrLines += "_.QUIT"
  $scrLines += "_Y"
  Set-Content -Path $scrPath -Value $scrLines -Encoding ASCII

  $readyPath = "$ResultJsonPath.ready"
  if (Test-Path -LiteralPath $readyPath) { Remove-Item -LiteralPath $readyPath -Force }
  if (Test-Path -LiteralPath $ResultJsonPath) { Remove-Item -LiteralPath $ResultJsonPath -Force }

  $stagedOutputDwg = Join-Path $workDir "staged_output.dwg"
  $prevPlan = $env:ACIES_SHEET_SETUP_PLAN
  $prevRes = $env:ACIES_SHEET_SETUP_RESULT
  $prevOut = $env:ACIES_SHEET_SETUP_OUTPUT
  $env:ACIES_SHEET_SETUP_PLAN = $PlanJsonPath
  $env:ACIES_SHEET_SETUP_RESULT = $ResultJsonPath
  $env:ACIES_SHEET_SETUP_OUTPUT = $stagedOutputDwg

  try {
    $out = Invoke-WithAcadIsolation { param($profileName, $profileDir)
      & $corePath /i $targetDwg /s $scrPath /l en-US /isolate $profileName $profileDir 2>&1
    }
  } finally {
    $env:ACIES_SHEET_SETUP_PLAN = $prevPlan
    $env:ACIES_SHEET_SETUP_RESULT = $prevRes
    $env:ACIES_SHEET_SETUP_OUTPUT = $prevOut
  }

  $cleanLines = @()
  foreach ($line in $out) {
    $text = ([string]$line) -replace "`0", ""
    if ($text.Trim()) {
      $cleanLines += $text.TrimEnd()
      if ($text -match "PROGRESS:|ACIES_SHEET_SETUP_OK:") {
        Write-Host $text.Trim()
      }
    }
  }

  if (-not (Test-Path -LiteralPath $readyPath) -or -not (Test-Path -LiteralPath $stagedOutputDwg)) {
    Write-AcadOutputTail -Label "SheetSetup" -Lines $cleanLines -Count 15
    Write-Host "PROGRESS: ERROR: SheetSetup did not produce a ready marker for $targetDwg"
    exit 6
  }

  Copy-Item -LiteralPath $stagedOutputDwg -Destination $targetDwg -Force
  exit 0
} finally {
  if (Test-Path -LiteralPath $workDir) {
    Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue
  }
}
