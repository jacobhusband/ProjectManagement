param(
  [Parameter(Mandatory = $true)][string]$AcadCore,
  [Parameter(Mandatory = $true)][string]$FilesListPath
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot 'AutoCadDiscovery.ps1')

if (-not (Test-Path -LiteralPath $AcadCore)) {
  Write-Host "PROGRESS: ERROR: AutoCAD Core Console not found at $AcadCore"
  exit 1
}

if (-not (Test-Path -LiteralPath $FilesListPath)) {
  Write-Host "PROGRESS: ERROR: Files list not found at $FilesListPath"
  exit 1
}

$dwgFiles = @(
  Get-Content -LiteralPath $FilesListPath -Encoding UTF8 |
    ForEach-Object { $_.ToString().Trim() } |
    Where-Object {
      $_ -and
      (Test-Path -LiteralPath $_) -and
      ([IO.Path]::GetExtension($_) -ieq ".dwg")
    } |
    ForEach-Object { [IO.Path]::GetFullPath($_) } |
    Select-Object -Unique
)

$tempRoot = Join-Path $env:TEMP ("acies-list-xrefs-" + [guid]::NewGuid().ToString("N"))
New-Item -Path $tempRoot -ItemType Directory -Force | Out-Null

function Resolve-FastXrefWorkerDll {
  param([string]$AcadCorePath)
  $tfm = "net8.0-windows"
  try {
    $ver = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($AcadCorePath)
    if ($ver -and $ver.FileMajorPart -gt 0) {
      $tfm = if ($ver.FileMajorPart -ge 25) { "net8.0-windows" } else { "net48" }
    }
    elseif ($AcadCorePath -match 'AutoCAD\s+(20\d{2})') {
      $tfm = if ([int]$Matches[1] -ge 2025) { "net8.0-windows" } else { "net48" }
    }
  }
  catch {}
  $candidate = Join-Path $PSScriptRoot ("XrefsAndLayersWorker-bin\$tfm\XrefsAndLayersWorker.dll")
  if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
  return ""
}

try {
  $resultsByPath = @{}
  $fallbackDwgs = New-Object 'System.Collections.Generic.List[string]'

  $workerDll = Resolve-FastXrefWorkerDll -AcadCorePath $AcadCore
  $usedFast = $false
  if ($workerDll -and $dwgFiles.Count -gt 0) {
    $stagedDll = Join-Path $tempRoot "XrefsAndLayersWorker.dll"
    Copy-Item -LiteralPath $workerDll -Destination $stagedDll -Force
    $fastListFile = Join-Path $tempRoot "fast_list_files.txt"
    $fastOutFile = Join-Path $tempRoot "fast_list_out.tsv"
    $fastScrFile = Join-Path $tempRoot "fast_list.scr"
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($fastListFile, [string[]]$dwgFiles, $utf8NoBom)

    $dllEsc = $stagedDll -replace "\\", "/"
    $fastLines = @(Get-AcadTrustedLoadScriptLines -LoadLines @("(command `"_.NETLOAD`" `"$dllEsc`")")) + @(
      "ACIESXLSFASTLIST",
      "_.QUIT",
      "_Y"
    )
    Set-Content -LiteralPath $fastScrFile -Value ($fastLines -join "`r`n") -Encoding ASCII

    Write-Host "PROGRESS: Fast-reading XREFs from $($dwgFiles.Count) drawing(s)..."
    $env:ACIES_XLS_LIST_FILES = $fastListFile
    $env:ACIES_XLS_LIST_OUT = $fastOutFile
    Invoke-WithAcadIsolation { param($profileName, $profileDir)
      & $AcadCore /s "$fastScrFile" /isolate $profileName $profileDir 2>&1 | Out-Null
    }
    Remove-Item Env:\ACIES_XLS_LIST_FILES -ErrorAction SilentlyContinue
    Remove-Item Env:\ACIES_XLS_LIST_OUT -ErrorAction SilentlyContinue

    if ((Test-Path -LiteralPath "$fastOutFile.ready" -PathType Leaf) -and (Test-Path -LiteralPath $fastOutFile -PathType Leaf)) {
      $usedFast = $true
      $failedSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
      $refsMap = @{}
      foreach ($d in $dwgFiles) { $refsMap[$d.ToLowerInvariant()] = New-Object 'System.Collections.Generic.List[object]' }

      foreach ($line in @(Get-Content -LiteralPath $fastOutFile -Encoding UTF8)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $cols = @($line -split "`t")
        if ($cols[0] -eq "FAIL" -and $cols.Count -ge 2) {
          [void]$failedSet.Add($cols[1])
        }
        elseif ($cols[0] -eq "REF" -and $cols.Count -ge 5) {
          $srcKey = $cols[1].ToLowerInvariant()
          if (-not $refsMap.ContainsKey($srcKey)) { continue }
          $name = $cols[2].Trim()
          $refPath = $cols[3].Trim()
          $space = $cols[4].Trim().ToLowerInvariant()
          $fileName = if ($refPath) { [IO.Path]::GetFileName($refPath) } else { "" }
          $baseName = if ($fileName) { [IO.Path]::GetFileNameWithoutExtension($fileName) } else { $name }
          $refsMap[$srcKey].Add([pscustomobject]@{
            name = $name
            path = $refPath
            fileName = $fileName
            baseName = $baseName
            space = $space
          })
        }
      }

      foreach ($d in $dwgFiles) {
        if ($failedSet.Contains($d)) {
          $fallbackDwgs.Add($d)
        }
        else {
          $srcKey = $d.ToLowerInvariant()
          $resultsByPath[$srcKey] = [pscustomobject]@{
            sourceDwg = $d
            references = @($refsMap[$srcKey] | ForEach-Object { $_ })
          }
        }
      }
    }
  }

  if (-not $usedFast) {
    foreach ($d in $dwgFiles) { $fallbackDwgs.Add($d) }
  }

  $lispDwgs = @($fallbackDwgs | ForEach-Object { $_ })
  if ($lispDwgs.Count -gt 0) {
  $lispPath = Join-Path $tempRoot "list_xrefs.lsp"
  $scrPath = Join-Path $tempRoot "list_xrefs.scr"
  $lispPathForAcad = $lispPath -replace "\\", "/"

  $lisp = @'
(defun c:LISTXREFS (/ outPath out blk flags name refPath targetUpper ssAll idx ent ed entName tab hasModel hasPaper hasBlock spaceTag)
  (setq outPath (getenv "ACIES_XREF_OUT"))
  (if outPath
    (progn
      (setq out (open outPath "a"))
      (if out
        (progn
          ;; Fetch INSERT entities once and match block names literally so characters
          ;; like '#', '@', '.', '*', '?' in XREF names are never treated as wildcards.
          (setq ssAll (ssget "_X" '((0 . "INSERT"))))
          (setq blk (tblnext "BLOCK" T))
          (while blk
            (setq flags (cdr (assoc 70 blk)))
            (setq name (cdr (assoc 2 blk)))
            (setq refPath (cdr (assoc 1 blk)))
            (if (and flags name refPath (/= refPath "") (/= 0 (logand flags 12)) (= 0 (logand flags 16)))
              (progn
                (setq targetUpper (strcase name)
                      hasModel nil
                      hasPaper nil
                      hasBlock nil)
                (if ssAll
                  (progn
                    (setq idx 0)
                    (repeat (sslength ssAll)
                      (setq ent (ssname ssAll idx)
                            ed (entget ent)
                            entName (cdr (assoc 2 ed))
                            tab (cdr (assoc 410 ed)))
                      (if (and entName (= (strcase entName) targetUpper))
                        (cond
                          ((and tab (= (strcase tab) "MODEL")) (setq hasModel T))
                          (tab (setq hasPaper T))
                          (T (setq hasBlock T))
                        )
                      )
                      (setq idx (1+ idx))
                    )
                  )
                )
                (setq spaceTag
                  (cond
                    ((and hasModel hasPaper) "both")
                    (hasModel "model")
                    (hasPaper "paper")
                    (hasBlock "block")
                    (T "uninserted")
                  )
                )
                (write-line (strcat name "\t" refPath "\t" spaceTag) out)
              )
            )
            (setq blk (tblnext "BLOCK"))
          )
          (close out)
        )
      )
    )
  )
  (princ)
)
'@
  Set-Content -LiteralPath $lispPath -Value $lisp -Encoding Default

  # Scripts already use command-line file prompts. Leave registry-backed FILEDIA alone.
  # Core Console treats an opened drawing as changed and resaves it unless QUIT
  # is answered on its own line, so "_Y" discards.
  $loadLines = Get-AcadTrustedLoadScriptLines -LoadLines @("(load `"$lispPathForAcad`")")
  $scriptLines = @("CMDECHO 0") + $loadLines + @(
    "LISTXREFS",
    "_.QUIT",
    "_Y"
  )
  Set-Content -LiteralPath $scrPath -Value ($scriptLines -join "`r`n") -Encoding Default

  $index = 0
  foreach ($dwg in $lispDwgs) {
    $index++
    $outPath = Join-Path $tempRoot (([guid]::NewGuid().ToString("N")) + ".txt")
    $env:ACIES_XREF_OUT = $outPath
    Write-Host "PROGRESS: Reading XREFs from $([IO.Path]::GetFileName($dwg)) ($index of $($lispDwgs.Count))"
    # Read a copy: the saved XREF paths are in the file itself, and the working
    # drawing is then never opened, locked or resaved by the scan.
    $scanCopy = Join-Path $tempRoot (([guid]::NewGuid().ToString("N")) + ".dwg")
    try {
      Copy-Item -LiteralPath $dwg -Destination $scanCopy -Force
    }
    catch {
      Write-Host "PROGRESS: Could not read $([IO.Path]::GetFileName($dwg)): $_"
      continue
    }
    Invoke-WithAcadIsolation { param($profileName, $profileDir)
      & $AcadCore /i "$scanCopy" /s "$scrPath" /isolate $profileName $profileDir 2>&1 | Out-Null
    }
    Remove-Item -LiteralPath $scanCopy -Force -ErrorAction SilentlyContinue

    $refs = @()
    if (Test-Path -LiteralPath $outPath) {
      $refs = @(
        Get-Content -LiteralPath $outPath -Encoding Default |
          ForEach-Object {
            $line = $_.ToString()
            if (-not $line.Trim()) { return }
            $parts = $line -split "`t", 3
            $name = $parts[0].Trim()
            $refPath = if ($parts.Count -gt 1) { $parts[1].Trim() } else { "" }
            $space = if ($parts.Count -gt 2) { $parts[2].Trim().ToLowerInvariant() } else { "" }
            $fileName = if ($refPath) { [IO.Path]::GetFileName($refPath) } else { "" }
            $baseName = if ($fileName) { [IO.Path]::GetFileNameWithoutExtension($fileName) } else { $name }
            [pscustomobject]@{
              name = $name
              path = $refPath
              fileName = $fileName
              baseName = $baseName
              space = $space
            }
          }
      )
    }

    $resultsByPath[$dwg.ToLowerInvariant()] = [pscustomobject]@{
      sourceDwg = $dwg
      references = $refs
    }
  }
  }

  $results = @()
  foreach ($d in $dwgFiles) {
    $k = $d.ToLowerInvariant()
    if ($resultsByPath.ContainsKey($k)) { $results += $resultsByPath[$k] }
  }

  $json = $results | ConvertTo-Json -Depth 8 -Compress
  Write-Host "XREF_JSON:$json"
}
finally {
  Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_XREF_OUT -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_XLS_LIST_FILES -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_XLS_LIST_OUT -ErrorAction SilentlyContinue
}
