# Shared by the CAD scripts, which all dot-source this file.
#
# Find-AcadCoreConsole finds installed AutoCAD Core Consoles (accoreconsole.exe). It is the
# scripts' fallback when the app did not pass -AcadCore; keep it in step with
# discover_autocad_installs() in main.py, which fills the app's AutoCAD picker.
#
# Autodesk records every install folder under HKLM\SOFTWARE\Autodesk\AutoCAD, so this
# finds AutoCAD on any drive and any future release. The Program Files scan covers
# installs whose registry entries are missing.

# Core Console can save profile-backed settings even when a script is interrupted.
function Invoke-WithAcadIsolation {
  param([Parameter(Mandatory = $true)][scriptblock]$Action)

  $isolation = New-AcadIsolationProfile
  try {
    & $Action $isolation.Name $isolation.Folder
  }
  finally {
    Remove-AcadIsolationProfile -Folder $isolation.Folder
  }
}

# For launches that outlive one call (the parallel plot pool): pass Name and Folder to
# /isolate, then Remove-AcadIsolationProfile once that process has exited.
function New-AcadIsolationProfile {
  $name = 'AciesCore' + [guid]::NewGuid().ToString('N')
  $temp = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
  return [pscustomobject]@{ Name = $name; Folder = (Join-Path $temp $name) }
}

function Remove-AcadIsolationProfile {
  param([string]$Folder)

  if (-not $Folder) { return }
  $temp = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
  $name = [IO.Path]::GetFileName($Folder)
  if (([IO.Path]::GetDirectoryName($Folder) -ne $temp.TrimEnd('\')) -or
      ($name -notmatch '^AciesCore[0-9a-f]{32}$')) { return }
  if (Test-Path -LiteralPath $Folder) {
    Remove-Item -LiteralPath $Folder -Recurse -Force -ErrorAction SilentlyContinue
  }
  # /isolate also creates a persistent per-launch registry tree.
  $base = 'HKCU:\Software\AppDataLow\Software\Autodesk\AutoCAD'
  foreach ($version in Get-ChildItem -LiteralPath $base -ErrorAction SilentlyContinue) {
    if ($version.PSChildName -notmatch '^R\d+\.\d+$') { continue }
    $parent = $null
    try {
      $parent = $version.OpenSubKey('CoreUser', $true)
      if ($parent) { $parent.DeleteSubKeyTree($name, $false) }
    }
    catch {
      Write-Warning "Could not remove temporary AutoCAD profile $name. $_"
    }
    finally {
      if ($parent) { $parent.Dispose() }
    }
  }
}

# Returns .scr lines that lower SECURELOAD only for -LoadLines (LOAD/NETLOAD of the tool's
# own files from the temp folder) and then restore the user's value.
function Get-AcadTrustedLoadScriptLines {
  param([Parameter(Mandatory = $true)][string[]]$LoadLines)

  return @('(setq aciesSavedSecureLoad (getvar "SECURELOAD"))', '(setvar "SECURELOAD" 0)') +
    $LoadLines +
    @('(setvar "SECURELOAD" aciesSavedSecureLoad)')
}

# Prints the end of what AutoCAD wrote during a failed run, one "ACAD_OUTPUT[label]: ..."
# line each. The app keeps these lines in its log and shows the last one with the error,
# so a failure on someone else's PC can be read without collecting files from it.
# -Lines takes output already in memory; -Paths takes the redirected output files.
function Write-AcadOutputTail {
  param(
    [string]$Label = "",
    [object[]]$Lines = @(),
    [string[]]$Paths = @(),
    [int]$Count = 12
  )

  $all = New-Object 'System.Collections.Generic.List[string]'
  foreach ($line in $Lines) {
    if ($null -ne $line) { $all.Add("$line") }
  }
  foreach ($path in $Paths) {
    if ([string]::IsNullOrWhiteSpace($path) -or -not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
    foreach ($line in @(Get-Content -LiteralPath $path -ErrorAction SilentlyContinue)) {
      if ($null -ne $line) { $all.Add("$line") }
    }
  }

  # The Core Console writes UTF-16, which arrives here with a NUL after every character,
  # and it redraws its prompt with backspaces.
  $clean = @(
    $all |
      ForEach-Object { ($_ -replace '[\x00-\x08\x0B-\x1F]', '').Trim() } |
      Where-Object { $_ }
  )
  if ($clean.Count -eq 0) {
    Write-Host "ACAD_OUTPUT[$Label]: (AutoCAD wrote no output)"
    return
  }
  foreach ($line in @($clean | Select-Object -Last $Count)) {
    if ($line.Length -gt 300) { $line = $line.Substring(0, 300) }
    Write-Host "ACAD_OUTPUT[$Label]: $line"
  }
}

function Find-AcadCoreConsole {
  param(
    [string[]]$ProgramFilesRoots = @($env:ProgramW6432, $env:ProgramFiles),
    [switch]$SkipRegistry,
    # The oldest release the CAD scripts still support.
    [int]$MinYear = 2020
  )

  $candidates = @()

  if (-not $SkipRegistry) {
    $registryRoot = 'HKLM:\SOFTWARE\Autodesk\AutoCAD'
    if (Test-Path -LiteralPath $registryRoot) {
      foreach ($release in @(Get-ChildItem -LiteralPath $registryRoot -ErrorAction SilentlyContinue)) {
        foreach ($product in @(Get-ChildItem -LiteralPath $release.PSPath -ErrorAction SilentlyContinue)) {
          $properties = Get-ItemProperty -LiteralPath $product.PSPath -ErrorAction SilentlyContinue
          if ($properties -and $properties.AcadLocation) {
            $candidates += [pscustomobject]@{
              Folder = ([string]$properties.AcadLocation).Trim()
              Name   = [string]$properties.ProductName
            }
          }
        }
      }
    }
  }

  foreach ($root in $ProgramFilesRoots) {
    if ([string]::IsNullOrWhiteSpace($root)) { continue }
    $autodeskDir = Join-Path $root 'Autodesk'
    if (-not (Test-Path -LiteralPath $autodeskDir)) { continue }
    foreach ($dir in @(Get-ChildItem -LiteralPath $autodeskDir -Directory -Filter 'AutoCAD*20*' -ErrorAction SilentlyContinue)) {
      $candidates += [pscustomobject]@{ Folder = $dir.FullName; Name = $dir.Name }
    }
  }

  $found = @{}
  foreach ($candidate in $candidates) {
    if ([string]::IsNullOrWhiteSpace($candidate.Folder)) { continue }
    $exe = Join-Path $candidate.Folder 'accoreconsole.exe'
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { continue }
    $exe = [System.IO.Path]::GetFullPath($exe)

    # The folder name ("AutoCAD 2025") is the most reliable label; the registry
    # product name ("AutoCAD 2025 - English") covers renamed folders.
    $year = 0
    foreach ($text in @((Split-Path -Leaf $candidate.Folder.TrimEnd('\', '/')), $candidate.Name)) {
      if ($text -match 'AutoCAD(?:\s+[A-Za-z]+)*\s+(\d{4})(?!\d)') { $year = [int]$Matches[1]; break }
    }
    if ($year -and $year -lt $MinYear) { continue }

    $key = $exe.ToLowerInvariant()
    if (-not $found.ContainsKey($key)) {
      $found[$key] = [pscustomobject]@{ Year = $year; Path = $exe }
    }
  }

  # Newest release first; installs whose year could not be read sort last.
  return @($found.Values | Sort-Object -Property @{ Expression = 'Year'; Descending = $true }, 'Path')
}
