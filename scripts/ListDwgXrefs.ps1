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

try {
  $lispPath = Join-Path $tempRoot "list_xrefs.lsp"
  $scrPath = Join-Path $tempRoot "list_xrefs.scr"
  $lispPathForAcad = $lispPath -replace "\\", "/"

  $lisp = @'
(defun c:LISTXREFS (/ outPath out blk flags name refPath ssAll ssModel hasModel hasPaper spaceTag)
  (setq outPath (getenv "ACIES_XREF_OUT"))
  (if outPath
    (progn
      (setq out (open outPath "a"))
      (if out
        (progn
          (setq blk (tblnext "BLOCK" T))
          (while blk
            (setq flags (cdr (assoc 70 blk)))
            (setq name (cdr (assoc 2 blk)))
            (setq refPath (cdr (assoc 1 blk)))
            (if (and flags name refPath (/= refPath "") (/= 0 (logand flags 12)))
              (progn
                (setq ssAll (ssget "_X" (list '(0 . "INSERT") (cons 2 name))))
                (setq ssModel (ssget "_X" (list '(0 . "INSERT") (cons 2 name) '(410 . "Model"))))
                (setq hasModel (and ssModel (> (sslength ssModel) 0)))
                (setq hasPaper (and ssAll (> (sslength ssAll) (if ssModel (sslength ssModel) 0))))
                (setq spaceTag
                  (cond
                    ((and hasModel hasPaper) "both")
                    (hasModel "model")
                    (hasPaper "paper")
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

  $results = @()
  $index = 0
  foreach ($dwg in $dwgFiles) {
    $index++
    $outPath = Join-Path $tempRoot (([guid]::NewGuid().ToString("N")) + ".txt")
    $env:ACIES_XREF_OUT = $outPath
    Write-Host "PROGRESS: Reading XREFs from $([IO.Path]::GetFileName($dwg)) ($index of $($dwgFiles.Count))"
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
    & $AcadCore /i "$scanCopy" /s "$scrPath" 2>&1 | Out-Null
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

    $results += [pscustomobject]@{
      sourceDwg = $dwg
      references = $refs
    }
  }

  $json = $results | ConvertTo-Json -Depth 8 -Compress
  Write-Host "XREF_JSON:$json"
}
finally {
  Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_XREF_OUT -ErrorAction SilentlyContinue
}
