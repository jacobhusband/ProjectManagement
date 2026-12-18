param(
  [string]$AcadCore,
  [string]$ScanAllLayers = "true",
  [string]$FilesListPath = "",
  [string]$DefaultDirectory = "",
  [string]$FreezePatterns = "",
  [string]$ThawPatterns = "",
  [string]$DeletePatterns = ""
)

function ConvertTo-PatternArray {
  param([string]$Value)
  if ([string]::IsNullOrWhiteSpace($Value)) { return @() }
  return @(
    $Value -split ';' |
      ForEach-Object { $_.Trim() } |
      Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
  )
}

function Test-IsProtectedDeleteLayer {
  param([string]$LayerName)
  if ([string]::IsNullOrWhiteSpace($LayerName)) { return $true }
  $trimmed = $LayerName.Trim()
  if ($trimmed -ieq "0" -or $trimmed -ieq "Defpoints") { return $true }
  if ($trimmed.Contains('|')) { return $true }
  return $false
}

$freezePatternList = ConvertTo-PatternArray $FreezePatterns
$thawPatternList = ConvertTo-PatternArray $ThawPatterns
$deletePatternList = ConvertTo-PatternArray $DeletePatterns
$usePatternMode = ($freezePatternList.Count -gt 0 -or $thawPatternList.Count -gt 0 -or $deletePatternList.Count -gt 0)

function Convert-ToBool {
  param(
    [object]$Value,
    [bool]$DefaultValue = $true
  )
  if ($null -eq $Value) { return $DefaultValue }
  $text = $Value.ToString().Trim()
  if ($text.StartsWith('$')) { $text = $text.Substring(1) }
  switch -Regex ($text) {
    '^(1|true|t|yes|y)$' { return $true }
    '^(0|false|f|no|n)$' { return $false }
    default { return $DefaultValue }
  }
}

$ScanAllLayers = Convert-ToBool $ScanAllLayers $true

function Resolve-DialogInitialDirectory {
  param(
    [string]$CandidatePath,
    [string]$FallbackPath = ""
  )

  if ([string]::IsNullOrWhiteSpace($CandidatePath)) { return $FallbackPath }
  $resolvedPath = $CandidatePath.Trim()
  if (Test-Path -Path $resolvedPath -PathType Leaf) {
    $resolvedPath = Split-Path -Path $resolvedPath -Parent
  }
  if (-not [string]::IsNullOrWhiteSpace($resolvedPath) -and (Test-Path -Path $resolvedPath -PathType Container)) {
    return $resolvedPath
  }
  return $FallbackPath
}

# ---------------- CONFIGURATION ----------------
$ProcessTimeoutSeconds = 180
$ToolDir = Join-Path $env:LOCALAPPDATA "AcadHeadlessTools"

Write-Host "PROGRESS: Initializing script..."

# ---------------- 1) FIND ACCORECONSOLE ----------------
. (Join-Path $PSScriptRoot 'AutoCadDiscovery.ps1')
if ($AcadCore -and (Test-Path -LiteralPath $AcadCore -PathType Leaf)) {
  $acadCore = $AcadCore
}
else {
  $acadCore = $null
  $acadInstalls = @(Find-AcadCoreConsole)
  if ($acadInstalls.Count) {
    # Newest release first.
    $acadCore = $acadInstalls[0].Path
    Write-Host "PROGRESS: Found AutoCAD $($acadInstalls[0].Year) Core Console."
  }
}

if (-not $acadCore) {
  Write-Error "AutoCAD Core Console not found. Provide -AcadCore or install AutoCAD."
  exit 1
}

# ---------------- 2) SELECT FILES (STA wrapper) ----------------
if ([System.Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') {
  $ps = (Get-Process -Id $PID).Path
  $argsList = @("-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", $PSCommandPath)
  if ($AcadCore) { $argsList += @("-AcadCore", $AcadCore) }
  if ($PSBoundParameters.ContainsKey('ScanAllLayers')) {
    $argsList += @("-ScanAllLayers", $ScanAllLayers)
  }
  if ($PSBoundParameters.ContainsKey('FilesListPath') -and -not [string]::IsNullOrWhiteSpace($FilesListPath)) {
    $argsList += @("-FilesListPath", $FilesListPath)
  }
  if ($PSBoundParameters.ContainsKey('DefaultDirectory') -and -not [string]::IsNullOrWhiteSpace($DefaultDirectory)) {
    $argsList += @("-DefaultDirectory", $DefaultDirectory)
  }
  if ($PSBoundParameters.ContainsKey('FreezePatterns') -and -not [string]::IsNullOrWhiteSpace($FreezePatterns)) {
    $argsList += @("-FreezePatterns", $FreezePatterns)
  }
  if ($PSBoundParameters.ContainsKey('ThawPatterns') -and -not [string]::IsNullOrWhiteSpace($ThawPatterns)) {
    $argsList += @("-ThawPatterns", $ThawPatterns)
  }
  if ($PSBoundParameters.ContainsKey('DeletePatterns') -and -not [string]::IsNullOrWhiteSpace($DeletePatterns)) {
    $argsList += @("-DeletePatterns", $DeletePatterns)
  }
  $child = Start-Process -FilePath $ps -ArgumentList $argsList -Wait -PassThru
  exit $child.ExitCode
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

# The desktop app starts this script with SW_HIDE to keep the console out of
# sight, and Windows applies that to the first window the script shows as well.
# Without an explicit show, that dialog stays invisible and the tool waits forever.
function Show-FormWindow {
  param([System.Windows.Forms.Form]$TargetForm)

  if ($null -eq $TargetForm) { return }
  if (-not ('AciesUi.NativeWindow' -as [type])) {
    Add-Type -Namespace AciesUi -Name NativeWindow -MemberDefinition '[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);'
  }
  [void][AciesUi.NativeWindow]::ShowWindow($TargetForm.Handle, 5)  # SW_SHOW
}

function Show-DwgFileSelectionPrompt {
  # Automated runs (tests, CI) set ACIES_NONINTERACTIVE=1. Nobody can answer a
  # picker there, and it would open in the last folder PowerShell used.
  if ($env:ACIES_NONINTERACTIVE -eq '1') {
    Write-Host "PROGRESS: Skipped the file picker because ACIES_NONINTERACTIVE is set."
    return $null
  }
  $promptForm = New-Object System.Windows.Forms.Form
  $promptForm.Text = "Select DWG file(s)"
  $promptForm.StartPosition = "CenterScreen"
  $promptForm.Size = New-Object System.Drawing.Size(560, 190)
  $promptForm.MinimumSize = New-Object System.Drawing.Size(560, 190)
  $promptForm.MaximumSize = New-Object System.Drawing.Size(560, 190)
  $promptForm.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
  $promptForm.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::Font
  $promptForm.MaximizeBox = $false
  $promptForm.MinimizeBox = $false
  $promptForm.TopMost = $true
  $promptForm.ShowInTaskbar = $true

  $lblPrompt = New-Object System.Windows.Forms.Label
  $lblPrompt.Text = "Choose one or more DWG files to process. This window stays on top until files are selected or you exit."
  $lblPrompt.Location = New-Object System.Drawing.Point(16, 16)
  $lblPrompt.Size = New-Object System.Drawing.Size(520, 52)
  $lblPrompt.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Left -bor [System.Windows.Forms.AnchorStyles]::Right
  $promptForm.Controls.Add($lblPrompt)

  $btnSelectFiles = New-Object System.Windows.Forms.Button
  $btnSelectFiles.Text = "Select DWG Files..."
  $btnSelectFiles.Size = New-Object System.Drawing.Size(210, 44)
  $btnSelectFiles.Location = New-Object System.Drawing.Point(222, 92)
  $btnSelectFiles.Anchor = [System.Windows.Forms.AnchorStyles]::Bottom -bor [System.Windows.Forms.AnchorStyles]::Right
  $btnSelectFiles.Font = New-Object System.Drawing.Font("Segoe UI", 9.5, [System.Drawing.FontStyle]::Bold)
  $btnSelectFiles.FlatStyle = [System.Windows.Forms.FlatStyle]::System
  $promptForm.Controls.Add($btnSelectFiles)

  $btnExitPrompt = New-Object System.Windows.Forms.Button
  $btnExitPrompt.Text = "Exit"
  $btnExitPrompt.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
  $btnExitPrompt.Size = New-Object System.Drawing.Size(110, 44)
  $btnExitPrompt.Location = New-Object System.Drawing.Point(434, 92)
  $btnExitPrompt.Anchor = [System.Windows.Forms.AnchorStyles]::Bottom -bor [System.Windows.Forms.AnchorStyles]::Right
  $btnExitPrompt.Font = New-Object System.Drawing.Font("Segoe UI", 10)
  $btnExitPrompt.FlatStyle = [System.Windows.Forms.FlatStyle]::System
  $promptForm.Controls.Add($btnExitPrompt)

  $promptForm.CancelButton = $btnExitPrompt
  $promptForm.AcceptButton = $btnSelectFiles

  $dlg = New-Object System.Windows.Forms.OpenFileDialog
  $dlg.Title = "Select DWG file(s)"
  $dlg.Filter = "DWG files (*.dwg)|*.dwg"
  $dlg.Multiselect = $true
  $dlg.CheckFileExists = $true
  $dlg.CheckPathExists = $true
  $dlg.RestoreDirectory = $true
  $dlg.InitialDirectory = Resolve-DialogInitialDirectory -CandidatePath $DefaultDirectory

  $btnSelectFiles.add_Click({
      $promptForm.TopMost = $true
      $promptForm.Activate()
      $result = $dlg.ShowDialog($promptForm)
      if ($result -eq [System.Windows.Forms.DialogResult]::OK -and $dlg.FileNames.Count -gt 0) {
        $promptForm.Tag = [string[]]$dlg.FileNames
        $promptForm.DialogResult = [System.Windows.Forms.DialogResult]::OK
        $promptForm.Close()
        return
      }
      $promptForm.TopMost = $true
      $promptForm.Activate()
      $promptForm.BringToFront()
    })

  $promptForm.add_Shown({
      Show-FormWindow $promptForm
      $promptForm.Activate()
      $promptForm.BringToFront()
      $btnSelectFiles.PerformClick()
    })

  # Keep this prompt from being minimized so it remains actionable.
  $promptForm.add_Resize({
      if ($promptForm.WindowState -eq [System.Windows.Forms.FormWindowState]::Minimized) {
        $promptForm.WindowState = [System.Windows.Forms.FormWindowState]::Normal
        $promptForm.Activate()
        $promptForm.BringToFront()
      }
    })

  $promptResult = $promptForm.ShowDialog()
  if ($promptResult -eq [System.Windows.Forms.DialogResult]::OK) {
    $selectedFiles = @($promptForm.Tag)
    if ($selectedFiles.Count -gt 0) {
      return $selectedFiles
    }
  }
  return $null
}

function Move-FormToPrimaryScreen {
  param([System.Windows.Forms.Form]$TargetForm)

  if ($null -eq $TargetForm) { return }
  $workingArea = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
  $x = $workingArea.Left + [Math]::Max(0, [int](($workingArea.Width - $TargetForm.Width) / 2))
  $y = $workingArea.Top + [Math]::Max(0, [int](($workingArea.Height - $TargetForm.Height) / 2))
  $TargetForm.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
  $TargetForm.Location = New-Object System.Drawing.Point($x, $y)
}

$files = @()
$filesListWasProvided = $PSBoundParameters.ContainsKey('FilesListPath')
$hasFilesListPath = $filesListWasProvided -and -not [string]::IsNullOrWhiteSpace($FilesListPath)
Write-Host "PROGRESS: TRACE files_list_param_bound=$([int]$filesListWasProvided) path=$FilesListPath"
if ($filesListWasProvided) {
  if ($hasFilesListPath) {
    Write-Host "PROGRESS: Received auto-selected files list: $FilesListPath"
    if (Test-Path -LiteralPath $FilesListPath -PathType Leaf) {
      Write-Host "PROGRESS: TRACE files_list_path_exists=1"
      $files = @(
        Get-Content -LiteralPath $FilesListPath -Encoding UTF8 |
          Where-Object { $_ -and $_.Trim() -and (Test-Path -LiteralPath $_.Trim() -PathType Leaf) } |
          ForEach-Object { $_.Trim() }
      )
      Write-Host "PROGRESS: TRACE files_list_valid_count=$($files.Count)"
      if ($files.Count -gt 0) {
        Write-Host "PROGRESS: Using $($files.Count) DWG file(s) from auto-selected project folder."
      }
      else {
        Write-Host "PROGRESS: Provided files list was empty. Opening file picker..."
      }
    }
    else {
      Write-Host "PROGRESS: TRACE files_list_path_exists=0"
      Write-Host "PROGRESS: Provided files list path was not found. Opening file picker..."
    }
  }
  else {
    Write-Host "PROGRESS: TRACE files_list_param_empty=1"
    Write-Host "PROGRESS: Files list parameter was provided without a path. Opening file picker..."
  }
}

if ($files -and $files.Count -gt 0) {
  Write-Host "PROGRESS: TRACE branch=auto_selected_files count=$($files.Count)"
}

if (-not $files -or $files.Count -eq 0) {
  Write-Host "PROGRESS: TRACE branch=manual_picker"
  Write-Host "PROGRESS: Waiting for user input..."
  $files = Show-DwgFileSelectionPrompt
  if (-not $files -or $files.Count -eq 0) {
    Write-Host "PROGRESS: CANCELLED: No files selected."
    exit 2
  }
}

# Normalize to a string array so single-file runs still behave like multi-file runs.
$files = @($files)
$inputFolder = ""
if ($files.Count -gt 0) {
  $inputFolder = Split-Path -Path ([string]$files[0]) -Parent
}
if (-not [string]::IsNullOrWhiteSpace($inputFolder)) {
  Write-Host "PROGRESS: INPUT_FOLDER: $inputFolder"
}

# ---------------- 3) PREP TOOL FOLDER ----------------
if (-not (Test-Path $ToolDir)) { New-Item -ItemType Directory -Path $ToolDir | Out-Null }

function Stop-ProcessTree {
  param([int]$ProcessId)
  try { & taskkill /PID $ProcessId /T /F | Out-Null } catch {
    try { Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue } catch {}
  }
}

function Invoke-AcadCore {
  param(
    [Parameter(Mandatory = $true)][string]$DwgPath,
    [Parameter(Mandatory = $true)][string]$ScriptPath,
    [Parameter(Mandatory = $true)][string]$OutLog,
    [Parameter(Mandatory = $true)][string]$ErrLog,
    [int]$TimeoutSeconds = 180
  )

  Invoke-WithAcadIsolation { param($profileName, $profileDir)
    $p = Start-Process -FilePath $acadCore `
      -ArgumentList "/i `"$DwgPath`" /s `"$ScriptPath`" /isolate $profileName `"$profileDir`"" `
      -PassThru -NoNewWindow `
      -RedirectStandardOutput $OutLog `
      -RedirectStandardError  $ErrLog

    if (-not $p.WaitForExit($TimeoutSeconds * 1000)) {
      Stop-ProcessTree -ProcessId $p.Id
      return @{ TimedOut = $true; ExitCode = $null; Pid = $p.Id }
    }
    $null = $p.WaitForExit()
    try { $p.Refresh() } catch {}
    $exitCode = $null
    try {
      if ($p.HasExited) {
        $exitCode = $p.ExitCode
      }
    }
    catch {
      $exitCode = $null
    }
    return @{ TimedOut = $false; ExitCode = $exitCode; Pid = $p.Id }
  }

}

function Get-TextFileLineCount {
  param([string]$Path)

  if ([string]::IsNullOrWhiteSpace($Path) -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) {
    return 0
  }
  return [int]((Get-Content -LiteralPath $Path -Encoding Default | Measure-Object -Line).Lines)
}

function Get-ManageLayersReportRows {
  param(
    [Parameter(Mandatory = $true)][string]$ReportPath,
    [int]$SkipLines = 0
  )

  if ([string]::IsNullOrWhiteSpace($ReportPath) -or -not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
    return @()
  }

  $allLines = @(Get-Content -LiteralPath $ReportPath -Encoding Default)
  if ($SkipLines -lt 0) { $SkipLines = 0 }
  if ($allLines.Count -le $SkipLines) {
    return @()
  }

  $rows = @()
  foreach ($line in @($allLines | Select-Object -Skip $SkipLines)) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $parts = @($line -split "`t", 11)
    while ($parts.Count -lt 11) {
      $parts += ""
    }
    $rows += [pscustomobject]@{
      DWG          = $parts[0]
      Layer        = $parts[1]
      OpType       = $parts[2]
      Exists       = $parts[3]
      WasCurrent   = $parts[4]
      WasOff       = $parts[5]
      WasFrozen    = $parts[6]
      WasLocked    = $parts[7]
      Action       = $parts[8]
      ResultFrozen = $parts[9]
      SaveStatus   = $parts[10]
    }
  }

  return @($rows)
}

function Join-ShortList {
  param(
    [string[]]$Values,
    [int]$MaxItems = 3
  )

  $items = @($Values | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
  if ($items.Count -eq 0) { return "" }
  if ($items.Count -le $MaxItems) { return ($items -join ", ") }
  return ("{0}, +{1} more" -f (($items | Select-Object -First $MaxItems) -join ", "), ($items.Count - $MaxItems))
}

function Test-ManageLayersAttempt {
  param(
    [object[]]$Rows,
    [string[]]$FreezeLayers = @(),
    [string[]]$ThawLayers = @(),
    [string[]]$DeleteLayers = @()
  )

  $rows = @($Rows)
  $freezeLayers = @($FreezeLayers | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
  $thawLayers = @($ThawLayers | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
  $deleteLayers = @($DeleteLayers | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })

  if ($rows.Count -eq 0) {
    return @{
      Success = $false
      Reason  = "No report rows were written."
    }
  }

  $saveRows = @($rows | Where-Object { $_.OpType -eq "SAVE" -and $_.Layer -eq "<DWG_SAVE>" })
  if ($saveRows.Count -eq 0) {
    return @{
      Success = $false
      Reason  = "No save confirmation row was written."
    }
  }

  $saveStatus = [string]$saveRows[-1].SaveStatus
  if ($saveStatus -ne "SAVE_OK") {
    $reason = if ([string]::IsNullOrWhiteSpace($saveStatus)) {
      "Save status was blank."
    }
    else {
      "Save status was $saveStatus."
    }
    return @{
      Success = $false
      Reason  = $reason
    }
  }

  $missing = New-Object 'System.Collections.Generic.List[string]'
  $mismatched = New-Object 'System.Collections.Generic.List[string]'

  foreach ($layerName in $deleteLayers) {
    $matches = @($rows | Where-Object { $_.OpType -eq "DELETE" -and $_.Layer -eq $layerName })
    if ($matches.Count -eq 0) {
      $missing.Add("DELETE:$layerName")
      continue
    }

    $row = $matches[-1]
    if ($row.Exists -eq "T" -and -not $row.Action.StartsWith("SKIP_PROTECTED") -and $row.ResultFrozen -ne "T") {
      $mismatched.Add("DELETE:$layerName->$($row.Action)")
    }
  }

  foreach ($layerName in $freezeLayers) {
    $matches = @($rows | Where-Object { $_.OpType -eq "FREEZE" -and $_.Layer -eq $layerName })
    if ($matches.Count -eq 0) {
      $missing.Add("FREEZE:$layerName")
      continue
    }

    $row = $matches[-1]
    if ($row.Exists -eq "T" -and $row.Action -ne "CONFLICT_DELETE_WINS" -and $row.ResultFrozen -ne "T") {
      $mismatched.Add("FREEZE:$layerName->$($row.ResultFrozen)")
    }
  }

  foreach ($layerName in $thawLayers) {
    $matches = @($rows | Where-Object { $_.OpType -eq "THAW" -and $_.Layer -eq $layerName })
    if ($matches.Count -eq 0) {
      $missing.Add("THAW:$layerName")
      continue
    }

    $row = $matches[-1]
    if ($row.Exists -eq "T" -and $row.Action -notin @("CONFLICT_DELETE_WINS", "CONFLICT_FREEZE_WINS") -and $row.ResultFrozen -ne "F") {
      $mismatched.Add("THAW:$layerName->$($row.ResultFrozen)")
    }
  }

  if ($missing.Count -gt 0) {
    return @{
      Success = $false
      Reason  = ("Missing report rows for {0}." -f (Join-ShortList -Values $missing))
    }
  }

  if ($mismatched.Count -gt 0) {
    return @{
      Success = $false
      Reason  = ("Layer state did not verify for {0}." -f (Join-ShortList -Values $mismatched))
    }
  }

  return @{
    Success    = $true
    Reason     = "Verified."
    SaveStatus = $saveStatus
  }
}

# ---------------- 4) EXTRACTION PHASE ----------------
$layerDumpFile = Join-Path $ToolDir "layers_dump.txt"
if (Test-Path $layerDumpFile) { Remove-Item $layerDumpFile -Force }

$lispReportPath = ($layerDumpFile -replace '\\', '/')

$extractLsp = Join-Path $ToolDir "extract.lsp"
$extractLspForLisp = ($extractLsp -replace '\\', '/')
$scanListFile = Join-Path $ToolDir "scan_files.txt"
$scanListForLisp = ($scanListFile -replace '\\', '/')

$extractLspContent = @"
(vl-load-com)

(defun _read-lines (path / f line lines)
  (setq f (open path "r"))
  (if f
    (progn
      (while (setq line (read-line f))
        (if (> (strlen line) 0)
          (setq lines (cons line lines))
        )
      )
      (close f)
      (reverse lines)
    )
  )
)

;;; Convert forward slashes to backslashes for Windows paths
(defun _fix-path (path)
  (vl-string-translate "/" "\\" path)
)

;;; Fallback: Original tblnext-based extraction for current document
(defun c:ExtractLayers (/ f lay)
  (setq f (open "$lispReportPath" "a"))
  (if f
    (progn
      (write-line (strcat "###DWG:" (getvar "DWGNAME")) f)
      (setq lay (tblnext "LAYER" T))
      (while lay
        (write-line (cdr (assoc 2 lay)) f)
        (setq lay (tblnext "LAYER"))
      )
      (close f)
    )
  )
  (princ)
)

;;; Try to create ObjectDBX document with current AutoCAD major version first, then fallbacks
(defun _create-dbx-doc (/ dbxDoc progIds progId acadVer dotPos majorVer)
  (setq acadVer (getvar "ACADVER"))
  (setq majorVer nil)
  (if (and acadVer (setq dotPos (vl-string-search "." acadVer)))
    (setq majorVer (substr acadVer 1 dotPos))
  )
  (setq progIds (list
    "ObjectDBX.AxDbDocument.25"  ; AutoCAD 2026
    "ObjectDBX.AxDbDocument.24"  ; AutoCAD 2025
    "ObjectDBX.AxDbDocument.23"  ; AutoCAD 2024
    "ObjectDBX.AxDbDocument.22"  ; AutoCAD 2023
    "ObjectDBX.AxDbDocument.21"  ; AutoCAD 2022
    "ObjectDBX.AxDbDocument.20"  ; AutoCAD 2021
    "ObjectDBX.AxDbDocument.19"  ; AutoCAD 2020
    "ObjectDBX.AxDbDocument.18"  ; AutoCAD 2019
    "ObjectDBX.AxDbDocument"     ; Generic fallback
  ))
  (if (and majorVer (> (strlen majorVer) 0))
    (setq progIds (cons (strcat "ObjectDBX.AxDbDocument." majorVer) progIds))
  )
  (setq dbxDoc nil)
  (foreach progId progIds
    (if (null dbxDoc)
      (setq dbxDoc (vl-catch-all-apply 'vlax-create-object (list progId)))
    )
    (if (vl-catch-all-error-p dbxDoc)
      (setq dbxDoc nil)
    )
  )
  dbxDoc
)

;;; ObjectDBX-based layer extraction (fast, database-only access)
(defun _extract-layers-dbx (dwgPath reportFile / fixedPath dbxDoc layers layObj f openErr)
  (setq fixedPath (_fix-path dwgPath))
  (if fixedPath
    (progn
      (setq dbxDoc (_create-dbx-doc))
      (if dbxDoc
        (progn
          (setq openErr
            (vl-catch-all-apply
              'vlax-invoke-method
              (list dbxDoc 'Open fixedPath)))

          (if (not (vl-catch-all-error-p openErr))
            (progn
              (setq f (open reportFile "a"))
              (if f
                (progn
                  (write-line
                    (strcat "###DWG:" (strcat (vl-filename-base fixedPath) ".dwg"))
                    f)
                  (setq layers (vlax-get-property dbxDoc 'Layers))
                  (vlax-for layObj layers
                    (write-line (vlax-get-property layObj 'Name) f)
                  )
                  (close f)
                  (vlax-release-object dbxDoc)
                  T
                )
                (progn (vlax-release-object dbxDoc) nil)
              )
            )
            (progn (vlax-release-object dbxDoc) nil)
          )
        )
        nil
      )
    )
    nil
  )
)

;;; True when dwgPath is the drawing this console session was started on (/i).
(defun _session-drawing-p (dwgPath)
  (= (strcase (_fix-path dwgPath))
     (strcase (strcat (getvar "DWGPREFIX") (getvar "DWGNAME"))))
)

;;; Leave the console without saving. A drawing that loads dirty (unresolved
;;; xrefs, custom objects) makes QUIT ask "Really want to discard all changes?",
;;; and answering N would leave the console waiting or resave the DWG.
(defun _quit-discard ()
  (if (/= 0 (getvar "DBMOD"))
    (command "_.QUIT" "_Y")
    (command "_.QUIT")
  )
)

;;; Batch: ObjectDBX for every file. A file ObjectDBX cannot read is read
;;; directly when it is the session drawing; otherwise it is left out of the
;;; dump and PowerShell re-runs it in its own console session. Never use
;;; _.OPEN here: it prompts on a dirty drawing and the script cannot answer.
(defun c:ExtractLayersBatch (/ files dwgPath)
  (setq files (_read-lines "$scanListForLisp"))
  (foreach dwgPath files
    (if (not (_extract-layers-dbx dwgPath "$lispReportPath"))
      (if (_session-drawing-p dwgPath)
        (c:ExtractLayers)
      )
    )
  )
  (_quit-discard)
  (princ)
)

;;; Single-file fallback, run on a file opened with /i by PowerShell.
(defun c:ExtractLayersCurrent ()
  (c:ExtractLayers)
  (_quit-discard)
  (princ)
)
(princ)
"@
Set-Content -Path $extractLsp -Value $extractLspContent -Encoding Default

$extractScr = Join-Path $ToolDir "extract.scr"

if ($ScanAllLayers) {
  Write-Host "PROGRESS: Scanning $($files.Count) files for layers..."
}
else {
  Write-Host "PROGRESS: Scanning first file only for layers..."
}
$allLayers = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)

function Resolve-FastLayersWorkerDll {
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

function Invoke-AcadCoreBatch {
  param(
    [Parameter(Mandatory = $true)][string]$ScriptPath,
    [Parameter(Mandatory = $true)][string]$OutLog,
    [Parameter(Mandatory = $true)][string]$ErrLog,
    [int]$TimeoutSeconds = 180
  )

  Invoke-WithAcadIsolation { param($profileName, $profileDir)
    $p = Start-Process -FilePath $acadCore `
      -ArgumentList "/s `"$ScriptPath`" /isolate $profileName `"$profileDir`"" `
      -PassThru -NoNewWindow `
      -RedirectStandardOutput $OutLog `
      -RedirectStandardError  $ErrLog

    if (-not $p.WaitForExit($TimeoutSeconds * 1000)) {
      Stop-ProcessTree -Pid $p.Id
      return @{ TimedOut = $true; ExitCode = $null; Pid = $p.Id }
    }
    $null = $p.WaitForExit()
    try { $p.Refresh() } catch {}
    $exitCode = $null
    try { if ($p.HasExited) { $exitCode = $p.ExitCode } } catch {}
    return @{ TimedOut = $false; ExitCode = $exitCode; Pid = $p.Id }
  }
}

$fastWorkerDllSource = Resolve-FastLayersWorkerDll -AcadCorePath $acadCore
$stagedFastWorkerDll = ""
if ($fastWorkerDllSource) {
  $stagedFastWorkerDll = Join-Path $ToolDir ("XrefsAndLayersWorker-" + [guid]::NewGuid().ToString("N") + ".dll")
  Copy-Item -LiteralPath $fastWorkerDllSource -Destination $stagedFastWorkerDll -Force
}

$filesToScan = if ($ScanAllLayers) { $files } else { @($files[0]) }
if ($filesToScan.Count -eq 0) {
  Write-Warning "No files selected."
  exit
}

$usedFastScan = $false
if ($stagedFastWorkerDll -and (Test-Path -LiteralPath $stagedFastWorkerDll -PathType Leaf)) {
  $fastScanList = Join-Path $ToolDir "fast_layers_scan_list.txt"
  $fastScanOut = Join-Path $ToolDir "fast_layers_scan_out.tsv"
  $fastScanScr = Join-Path $ToolDir "fast_layers_scan.scr"
  $fastScanOutLog = Join-Path $ToolDir "fast_layers_scan.out.txt"
  $fastScanErrLog = Join-Path $ToolDir "fast_layers_scan.err.txt"
  Remove-Item "$fastScanOut","$fastScanOut.ready" -ErrorAction SilentlyContinue
  $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
  [System.IO.File]::WriteAllLines($fastScanList, [string[]]$filesToScan, $utf8NoBom)
  $dllEsc = $stagedFastWorkerDll -replace '\\', '/'
  $fastScanScrLines = @(Get-AcadTrustedLoadScriptLines -LoadLines @("(command `"_.NETLOAD`" `"$dllEsc`")")) + @(
    "ACIESXLSFASTSCAN",
    "_.QUIT", "_Y"
  )
  Set-Content -LiteralPath $fastScanScr -Value ($fastScanScrLines -join "`r`n") -Encoding ASCII
  $env:ACIES_XLS_SCAN_LIST = $fastScanList
  $env:ACIES_XLS_SCAN_OUT = $fastScanOut
  $env:ACIES_XLS_SCAN_ALL_LAYERS = if ($ScanAllLayers) { "1" } else { "0" }
  $fastScanTimeout = [Math]::Max($ProcessTimeoutSeconds, 60 + 15 * $filesToScan.Count)
  $fr = Invoke-AcadCoreBatch -ScriptPath $fastScanScr -OutLog $fastScanOutLog -ErrLog $fastScanErrLog -TimeoutSeconds $fastScanTimeout
  Remove-Item Env:\ACIES_XLS_SCAN_LIST,Env:\ACIES_XLS_SCAN_OUT,Env:\ACIES_XLS_SCAN_ALL_LAYERS -ErrorAction SilentlyContinue

  if (-not $fr.TimedOut -and (Test-Path -LiteralPath "$fastScanOut.ready" -PathType Leaf) -and (Test-Path -LiteralPath $fastScanOut -PathType Leaf)) {
    $hasFail = $false
    foreach ($line in @(Get-Content -LiteralPath $fastScanOut -Encoding UTF8)) {
      if ($line.StartsWith("FAIL`t")) { $hasFail = $true }
      elseif ($line.StartsWith("LAYER`t")) {
        $layName = $line.Substring(6).Trim()
        if (-not [string]::IsNullOrWhiteSpace($layName)) { [void]$allLayers.Add($layName) }
      }
    }
    if (-not $hasFail -and $allLayers.Count -gt 0) {
      $usedFastScan = $true
    }
  }
}

if (-not $usedFastScan) {
$filesToScan | ForEach-Object { ($_ -replace '\\', '/') } |
  Set-Content -Path $scanListFile -Encoding Default

# Core Console shows no dialogs, so profile-backed FILEDIA/CMDDIA/PROXYNOTICE are left alone.
$extractScrLines = @(Get-AcadTrustedLoadScriptLines -LoadLines @("(load `"$extractLspForLisp`")")) + @(
  "(c:ExtractLayersBatch)"
)
Set-Content -Path $extractScr -Value ($extractScrLines -join "`r`n") -Encoding Default

$outLog = Join-Path $ToolDir "extract_batch.out.txt"
$errLog = Join-Path $ToolDir "extract_batch.err.txt"
if (Test-Path $outLog) { Remove-Item $outLog -Force }
if (Test-Path $errLog) { Remove-Item $errLog -Force }

# ObjectDBX reads a file in seconds; a console that stays silent longer than this is stuck on a prompt.
$scanTimeoutSeconds = [Math]::Min($ProcessTimeoutSeconds * $filesToScan.Count, 120 + 30 * $filesToScan.Count)
$r = Invoke-AcadCore -DwgPath $filesToScan[0] -ScriptPath $extractScr -OutLog $outLog -ErrLog $errLog -TimeoutSeconds $scanTimeoutSeconds
if ($r.TimedOut) { Write-Host "Layer scan timed out." -ForegroundColor Red }
# Output files of the per-drawing fallback below, set only if it runs in this session.
$directScanLogs = @()

# Files ObjectDBX could not read have no ###DWG: marker in the dump. Re-run each in its own
# console session (opened with /i) instead of _.OPEN inside the batch session.
if (-not $r.TimedOut -and (Test-Path $layerDumpFile)) {
  $scannedNames = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
  foreach ($line in (Get-Content $layerDumpFile)) {
    $t = $line.Trim()
    if ($t.StartsWith("###DWG:", [System.StringComparison]::OrdinalIgnoreCase)) {
      [void]$scannedNames.Add($t.Substring(7))
    }
  }
  $unreadFiles = @($filesToScan | Where-Object { -not $scannedNames.Contains([System.IO.Path]::GetFileName($_)) })
  if ($unreadFiles.Count -gt 0) {
    $fallbackScr = Join-Path $ToolDir "extract_current.scr"
    Set-Content -Path $fallbackScr -Value ((@(Get-AcadTrustedLoadScriptLines -LoadLines @("(load `"$extractLspForLisp`")")) + @(
        "(c:ExtractLayersCurrent)"
      )) -join "`r`n") -Encoding Default
    foreach ($unread in $unreadFiles) {
      Write-Host "PROGRESS: Reading layers from $([System.IO.Path]::GetFileName($unread)) directly..."
      $fbOut = Join-Path $ToolDir "extract_current.out.txt"
      $fbErr = Join-Path $ToolDir "extract_current.err.txt"
      $fb = Invoke-AcadCore -DwgPath $unread -ScriptPath $fallbackScr -OutLog $fbOut -ErrLog $fbErr -TimeoutSeconds $ProcessTimeoutSeconds
      $directScanLogs = @($fbOut, $fbErr)
      if ($fb.TimedOut) { Write-Warning "Layer scan timed out for $unread" }
    }
  }
}

Write-Host "PROGRESS: Reading extracted data..."

if (-not (Test-Path $layerDumpFile)) {
  Write-AcadOutputTail -Label "layer scan" -Paths @($outLog, $errLog) -Count 20
  $scanProblem = if ($r.TimedOut) { "timed out after $scanTimeoutSeconds seconds" }
  elseif ($null -eq $r.ExitCode) { "finished without reporting any" }
  else { "exited with code $($r.ExitCode) without reporting any" }
  Write-Host "PROGRESS: ERROR: AutoCAD Core Console could not read the layers of the selected drawing(s): it $scanProblem. Its output is in $ToolDir"
  exit 1
}

$rawLayers = Get-Content $layerDumpFile
foreach ($line in $rawLayers) {
  if ([string]::IsNullOrWhiteSpace($line)) { continue }
  if ($line.Trim().StartsWith("###DWG:", [System.StringComparison]::OrdinalIgnoreCase)) { continue }
  [void]$allLayers.Add($line.Trim())
}
}

if ($allLayers.Count -eq 0) {
  Write-AcadOutputTail -Label "layer scan" -Paths @($outLog, $errLog) -Count 20
  if ($directScanLogs.Count -gt 0) {
    Write-AcadOutputTail -Label "layer scan, direct" -Paths $directScanLogs -Count 20
  }
  Write-Host "PROGRESS: ERROR: AutoCAD Core Console opened the selected drawing(s) but reported no layers. Its output is in $ToolDir"
  exit 1
}

# ---------------- 5) DETERMINE LAYERS TO FREEZE / THAW / DELETE ----------------
$allSorted = @($allLayers | Sort-Object)
$layersToFreezeSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
$layersToThawSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
$layersToDeleteSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)

if ($usePatternMode) {
  Write-Host "PROGRESS: Pattern mode enabled. DeletePatterns=[$($deletePatternList -join ', ')] FreezePatterns=[$($freezePatternList -join ', ')] ThawPatterns=[$($thawPatternList -join ', ')]."
  foreach ($layer in $allSorted) {
    $matchedDelete = $false
    if (-not (Test-IsProtectedDeleteLayer $layer)) {
      foreach ($pat in $deletePatternList) {
        if ($layer -like $pat) {
          [void]$layersToDeleteSet.Add($layer)
          $matchedDelete = $true
          break
        }
      }
    }
    if ($matchedDelete) { continue }
    $matchedFreeze = $false
    foreach ($pat in $freezePatternList) {
      if ($layer -like $pat) {
        [void]$layersToFreezeSet.Add($layer)
        $matchedFreeze = $true
        break
      }
    }
    if ($matchedFreeze) { continue }
    foreach ($pat in $thawPatternList) {
      if ($layer -like $pat) {
        [void]$layersToThawSet.Add($layer)
        break
      }
    }
  }
  Write-Host "PROGRESS: Pattern match -> $($layersToDeleteSet.Count) to delete, $($layersToFreezeSet.Count) to freeze, $($layersToThawSet.Count) to thaw."
}
else {
$form = New-Object System.Windows.Forms.Form
$form.Text = "Select Layers to Freeze or Thaw"
$form.StartPosition = "Manual"
$form.Size = New-Object System.Drawing.Size(1120, 740)
$form.MinimumSize = New-Object System.Drawing.Size(1120, 740)
$form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::Font
$form.TopMost = $true
$form.ShowInTaskbar = $true
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.WindowState = [System.Windows.Forms.FormWindowState]::Normal
Move-FormToPrimaryScreen $form

$lbl = New-Object System.Windows.Forms.Label
$lbl.Location = New-Object System.Drawing.Point(12, 12)
$lbl.Size = New-Object System.Drawing.Size(1090, 20)
$lbl.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Left -bor [System.Windows.Forms.AnchorStyles]::Right
$form.Controls.Add($lbl)

$lblFilter = New-Object System.Windows.Forms.Label
$lblFilter.Text = "Filter available:"
$lblFilter.Location = New-Object System.Drawing.Point(12, 40)
$lblFilter.Size = New-Object System.Drawing.Size(98, 22)
$form.Controls.Add($lblFilter)

$txtFilter = New-Object System.Windows.Forms.TextBox
$txtFilter.Location = New-Object System.Drawing.Point(112, 38)
$txtFilter.Size = New-Object System.Drawing.Size(240, 26)
$txtFilter.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Left
$form.Controls.Add($txtFilter)

$btnClear = New-Object System.Windows.Forms.Button
$btnClear.Text = "Clear"
$btnClear.Location = New-Object System.Drawing.Point(360, 36)
$btnClear.Size = New-Object System.Drawing.Size(70, 28)
$btnClear.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Left
$btnClear.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$form.Controls.Add($btnClear)

$lblAvailable = New-Object System.Windows.Forms.Label
$lblAvailable.Location = New-Object System.Drawing.Point(12, 74)
$lblAvailable.Size = New-Object System.Drawing.Size(400, 18)
$lblAvailable.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Left
$form.Controls.Add($lblAvailable)

$lblFreeze = New-Object System.Windows.Forms.Label
$lblFreeze.Location = New-Object System.Drawing.Point(538, 74)
$lblFreeze.Size = New-Object System.Drawing.Size(540, 18)
$lblFreeze.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Left -bor [System.Windows.Forms.AnchorStyles]::Right
$form.Controls.Add($lblFreeze)

$lblThaw = New-Object System.Windows.Forms.Label
$lblThaw.Location = New-Object System.Drawing.Point(538, 338)
$lblThaw.Size = New-Object System.Drawing.Size(540, 18)
$lblThaw.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Left -bor [System.Windows.Forms.AnchorStyles]::Right
$form.Controls.Add($lblThaw)

$listAvailable = New-Object System.Windows.Forms.ListBox
$listAvailable.Location = New-Object System.Drawing.Point(12, 96)
$listAvailable.Size = New-Object System.Drawing.Size(400, 504)
$listAvailable.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Bottom -bor [System.Windows.Forms.AnchorStyles]::Left
$listAvailable.SelectionMode = "MultiExtended"
$listAvailable.IntegralHeight = $false
$form.Controls.Add($listAvailable)

# --- Freeze button panel (middle-upper) ---
$movePanelFreeze = New-Object System.Windows.Forms.Panel
$movePanelFreeze.Location = New-Object System.Drawing.Point(418, 120)
$movePanelFreeze.Size = New-Object System.Drawing.Size(114, 196)
$movePanelFreeze.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Left
$form.Controls.Add($movePanelFreeze)

$btnAddFreeze = New-Object System.Windows.Forms.Button
$btnAddFreeze.Text = ">"
$btnAddFreeze.Size = New-Object System.Drawing.Size(80, 38)
$btnAddFreeze.Location = New-Object System.Drawing.Point(16, 14)
$btnAddFreeze.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$movePanelFreeze.Controls.Add($btnAddFreeze)

$btnAddAllFreeze = New-Object System.Windows.Forms.Button
$btnAddAllFreeze.Text = ">>"
$btnAddAllFreeze.Size = New-Object System.Drawing.Size(80, 38)
$btnAddAllFreeze.Location = New-Object System.Drawing.Point(16, 58)
$btnAddAllFreeze.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$movePanelFreeze.Controls.Add($btnAddAllFreeze)

$btnRemoveFreeze = New-Object System.Windows.Forms.Button
$btnRemoveFreeze.Text = "<"
$btnRemoveFreeze.Size = New-Object System.Drawing.Size(80, 38)
$btnRemoveFreeze.Location = New-Object System.Drawing.Point(16, 108)
$btnRemoveFreeze.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$movePanelFreeze.Controls.Add($btnRemoveFreeze)

$btnRemoveAllFreeze = New-Object System.Windows.Forms.Button
$btnRemoveAllFreeze.Text = "<<"
$btnRemoveAllFreeze.Size = New-Object System.Drawing.Size(80, 38)
$btnRemoveAllFreeze.Location = New-Object System.Drawing.Point(16, 152)
$btnRemoveAllFreeze.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$movePanelFreeze.Controls.Add($btnRemoveAllFreeze)

# --- Thaw button panel (middle-lower) ---
$movePanelThaw = New-Object System.Windows.Forms.Panel
$movePanelThaw.Location = New-Object System.Drawing.Point(418, 384)
$movePanelThaw.Size = New-Object System.Drawing.Size(114, 196)
$movePanelThaw.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Left
$form.Controls.Add($movePanelThaw)

$btnAddThaw = New-Object System.Windows.Forms.Button
$btnAddThaw.Text = ">"
$btnAddThaw.Size = New-Object System.Drawing.Size(80, 38)
$btnAddThaw.Location = New-Object System.Drawing.Point(16, 14)
$btnAddThaw.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$movePanelThaw.Controls.Add($btnAddThaw)

$btnAddAllThaw = New-Object System.Windows.Forms.Button
$btnAddAllThaw.Text = ">>"
$btnAddAllThaw.Size = New-Object System.Drawing.Size(80, 38)
$btnAddAllThaw.Location = New-Object System.Drawing.Point(16, 58)
$btnAddAllThaw.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$movePanelThaw.Controls.Add($btnAddAllThaw)

$btnRemoveThaw = New-Object System.Windows.Forms.Button
$btnRemoveThaw.Text = "<"
$btnRemoveThaw.Size = New-Object System.Drawing.Size(80, 38)
$btnRemoveThaw.Location = New-Object System.Drawing.Point(16, 108)
$btnRemoveThaw.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$movePanelThaw.Controls.Add($btnRemoveThaw)

$btnRemoveAllThaw = New-Object System.Windows.Forms.Button
$btnRemoveAllThaw.Text = "<<"
$btnRemoveAllThaw.Size = New-Object System.Drawing.Size(80, 38)
$btnRemoveAllThaw.Location = New-Object System.Drawing.Point(16, 152)
$btnRemoveAllThaw.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$movePanelThaw.Controls.Add($btnRemoveAllThaw)

$listToFreeze = New-Object System.Windows.Forms.ListBox
$listToFreeze.Location = New-Object System.Drawing.Point(538, 96)
$listToFreeze.Size = New-Object System.Drawing.Size(540, 236)
$listToFreeze.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Left -bor [System.Windows.Forms.AnchorStyles]::Right
$listToFreeze.SelectionMode = "MultiExtended"
$listToFreeze.IntegralHeight = $false
$form.Controls.Add($listToFreeze)

$listToThaw = New-Object System.Windows.Forms.ListBox
$listToThaw.Location = New-Object System.Drawing.Point(538, 360)
$listToThaw.Size = New-Object System.Drawing.Size(540, 240)
$listToThaw.Anchor = [System.Windows.Forms.AnchorStyles]::Top -bor [System.Windows.Forms.AnchorStyles]::Bottom -bor [System.Windows.Forms.AnchorStyles]::Left -bor [System.Windows.Forms.AnchorStyles]::Right
$listToThaw.SelectionMode = "MultiExtended"
$listToThaw.IntegralHeight = $false
$form.Controls.Add($listToThaw)

$btnOk = New-Object System.Windows.Forms.Button
$btnOk.Text = "Apply Freeze + Thaw"
$btnOk.DialogResult = [System.Windows.Forms.DialogResult]::OK
$btnOk.Size = New-Object System.Drawing.Size(240, 48)
$btnOk.Location = New-Object System.Drawing.Point(838, 620)
$btnOk.Anchor = [System.Windows.Forms.AnchorStyles]::Bottom -bor [System.Windows.Forms.AnchorStyles]::Right
$btnOk.Font = New-Object System.Drawing.Font("Segoe UI", 10, [System.Drawing.FontStyle]::Bold)
$btnOk.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$form.Controls.Add($btnOk)
$form.AcceptButton = $btnOk

$btnCancel = New-Object System.Windows.Forms.Button
$btnCancel.Text = "Cancel"
$btnCancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
$btnCancel.Size = New-Object System.Drawing.Size(110, 48)
$btnCancel.Location = New-Object System.Drawing.Point(720, 620)
$btnCancel.Anchor = [System.Windows.Forms.AnchorStyles]::Bottom -bor [System.Windows.Forms.AnchorStyles]::Right
$btnCancel.Font = New-Object System.Drawing.Font("Segoe UI", 10)
$btnCancel.FlatStyle = [System.Windows.Forms.FlatStyle]::System
$form.Controls.Add($btnCancel)
$form.CancelButton = $btnCancel

$form.add_Shown({
    Show-FormWindow $form
    $form.TopMost = $true
    $form.WindowState = [System.Windows.Forms.FormWindowState]::Normal
    Move-FormToPrimaryScreen $form
    $form.Activate()
    $form.BringToFront()
    $listAvailable.Focus()
  })

$form.add_Resize({
    if ($form.WindowState -eq [System.Windows.Forms.FormWindowState]::Minimized) {
      $form.WindowState = [System.Windows.Forms.FormWindowState]::Normal
      $form.Activate()
      $form.BringToFront()
    }
  })

function Update-MoveButtons {
  $btnAddFreeze.Enabled = $listAvailable.SelectedItems.Count -gt 0
  $btnAddAllFreeze.Enabled = $listAvailable.Items.Count -gt 0
  $btnRemoveFreeze.Enabled = $listToFreeze.SelectedItems.Count -gt 0
  $btnRemoveAllFreeze.Enabled = $listToFreeze.Items.Count -gt 0

  $btnAddThaw.Enabled = $listAvailable.SelectedItems.Count -gt 0
  $btnAddAllThaw.Enabled = $listAvailable.Items.Count -gt 0
  $btnRemoveThaw.Enabled = $listToThaw.SelectedItems.Count -gt 0
  $btnRemoveAllThaw.Enabled = $listToThaw.Items.Count -gt 0
}

function Refresh-LayerLists {
  param([string]$filterText)

  if ($null -eq $filterText) { $filterText = "" }
  $filterText = $filterText.Trim()

  $selectedAvailable = @()
  foreach ($item in $listAvailable.SelectedItems) { $selectedAvailable += $item.ToString() }
  $selectedToFreeze = @()
  foreach ($item in $listToFreeze.SelectedItems) { $selectedToFreeze += $item.ToString() }
  $selectedToThaw = @()
  foreach ($item in $listToThaw.SelectedItems) { $selectedToThaw += $item.ToString() }

  $availableLayers = @($allSorted | Where-Object {
      -not $layersToFreezeSet.Contains($_) -and -not $layersToThawSet.Contains($_)
    })
  if (-not [string]::IsNullOrWhiteSpace($filterText)) {
    $availableLayers = @($availableLayers | Where-Object { $_.IndexOf($filterText, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 })
  }

  $layersToFreezeSorted = @($layersToFreezeSet | Sort-Object)
  $layersToThawSorted = @($layersToThawSet | Sort-Object)

  $listAvailable.BeginUpdate()
  $listAvailable.Items.Clear()
  if ($availableLayers.Count -gt 0) {
    $listAvailable.Items.AddRange([object[]]$availableLayers)
  }
  $listAvailable.EndUpdate()

  $listToFreeze.BeginUpdate()
  $listToFreeze.Items.Clear()
  if ($layersToFreezeSorted.Count -gt 0) {
    $listToFreeze.Items.AddRange([object[]]$layersToFreezeSorted)
  }
  $listToFreeze.EndUpdate()

  $listToThaw.BeginUpdate()
  $listToThaw.Items.Clear()
  if ($layersToThawSorted.Count -gt 0) {
    $listToThaw.Items.AddRange([object[]]$layersToThawSorted)
  }
  $listToThaw.EndUpdate()

  foreach ($item in $selectedAvailable) {
    $idx = $listAvailable.Items.IndexOf($item)
    if ($idx -ge 0) { $listAvailable.SetSelected($idx, $true) }
  }
  foreach ($item in $selectedToFreeze) {
    $idx = $listToFreeze.Items.IndexOf($item)
    if ($idx -ge 0) { $listToFreeze.SetSelected($idx, $true) }
  }
  foreach ($item in $selectedToThaw) {
    $idx = $listToThaw.Items.IndexOf($item)
    if ($idx -ge 0) { $listToThaw.SetSelected($idx, $true) }
  }

  $lbl.Text = "Move layers to the Freeze list to freeze them, or to the Thaw list to thaw them. Layers left on the left are untouched."
  $lblAvailable.Text = "Available: $($availableLayers.Count)"
  $lblFreeze.Text = "To Freeze: $($layersToFreezeSorted.Count)"
  $lblThaw.Text = "To Thaw: $($layersToThawSorted.Count)"
  $btnOk.Enabled = ($layersToFreezeSorted.Count + $layersToThawSorted.Count) -gt 0
  Update-MoveButtons
}

function Add-SelectedAvailableToFreeze {
  $selected = @()
  foreach ($item in $listAvailable.SelectedItems) { $selected += $item.ToString() }
  foreach ($layerName in $selected) {
    [void]$layersToThawSet.Remove($layerName)
    [void]$layersToFreezeSet.Add($layerName)
  }
  Refresh-LayerLists $txtFilter.Text
  $listAvailable.Focus()
}

function Add-AllVisibleAvailableToFreeze {
  $visible = @()
  foreach ($item in $listAvailable.Items) { $visible += $item.ToString() }
  foreach ($layerName in $visible) {
    [void]$layersToThawSet.Remove($layerName)
    [void]$layersToFreezeSet.Add($layerName)
  }
  Refresh-LayerLists $txtFilter.Text
  $listAvailable.Focus()
}

function Remove-SelectedFreezeLayers {
  $selected = @()
  foreach ($item in $listToFreeze.SelectedItems) { $selected += $item.ToString() }
  foreach ($layerName in $selected) { [void]$layersToFreezeSet.Remove($layerName) }
  Refresh-LayerLists $txtFilter.Text
  $listToFreeze.Focus()
}

function Remove-AllFreezeLayers {
  $layersToFreezeSet.Clear()
  Refresh-LayerLists $txtFilter.Text
  $listAvailable.Focus()
}

function Add-SelectedAvailableToThaw {
  $selected = @()
  foreach ($item in $listAvailable.SelectedItems) { $selected += $item.ToString() }
  foreach ($layerName in $selected) {
    [void]$layersToFreezeSet.Remove($layerName)
    [void]$layersToThawSet.Add($layerName)
  }
  Refresh-LayerLists $txtFilter.Text
  $listAvailable.Focus()
}

function Add-AllVisibleAvailableToThaw {
  $visible = @()
  foreach ($item in $listAvailable.Items) { $visible += $item.ToString() }
  foreach ($layerName in $visible) {
    [void]$layersToFreezeSet.Remove($layerName)
    [void]$layersToThawSet.Add($layerName)
  }
  Refresh-LayerLists $txtFilter.Text
  $listAvailable.Focus()
}

function Remove-SelectedThawLayers {
  $selected = @()
  foreach ($item in $listToThaw.SelectedItems) { $selected += $item.ToString() }
  foreach ($layerName in $selected) { [void]$layersToThawSet.Remove($layerName) }
  Refresh-LayerLists $txtFilter.Text
  $listToThaw.Focus()
}

function Remove-AllThawLayers {
  $layersToThawSet.Clear()
  Refresh-LayerLists $txtFilter.Text
  $listAvailable.Focus()
}

$txtFilter.add_TextChanged({ Refresh-LayerLists $txtFilter.Text })

$btnClear.add_Click({
    $txtFilter.Text = ""
    $txtFilter.Focus()
  })

$listAvailable.add_SelectedIndexChanged({ Update-MoveButtons })
$listToFreeze.add_SelectedIndexChanged({ Update-MoveButtons })
$listToThaw.add_SelectedIndexChanged({ Update-MoveButtons })

$btnAddFreeze.add_Click({ Add-SelectedAvailableToFreeze })
$btnAddAllFreeze.add_Click({ Add-AllVisibleAvailableToFreeze })
$btnRemoveFreeze.add_Click({ Remove-SelectedFreezeLayers })
$btnRemoveAllFreeze.add_Click({ Remove-AllFreezeLayers })

$btnAddThaw.add_Click({ Add-SelectedAvailableToThaw })
$btnAddAllThaw.add_Click({ Add-AllVisibleAvailableToThaw })
$btnRemoveThaw.add_Click({ Remove-SelectedThawLayers })
$btnRemoveAllThaw.add_Click({ Remove-AllThawLayers })

$listToFreeze.add_DoubleClick({ Remove-SelectedFreezeLayers })
$listToThaw.add_DoubleClick({ Remove-SelectedThawLayers })

$listToFreeze.add_KeyDown({
    param($sender, $e)
    if ($e.KeyCode -eq [System.Windows.Forms.Keys]::Delete -or $e.KeyCode -eq [System.Windows.Forms.Keys]::Back) {
      Remove-SelectedFreezeLayers
      $e.Handled = $true
    }
  })

$listToThaw.add_KeyDown({
    param($sender, $e)
    if ($e.KeyCode -eq [System.Windows.Forms.Keys]::Delete -or $e.KeyCode -eq [System.Windows.Forms.Keys]::Back) {
      Remove-SelectedThawLayers
      $e.Handled = $true
    }
  })

Refresh-LayerLists ""

Write-Host "PROGRESS: Waiting for layer selection..."
Write-Host "PROGRESS: Layer selection dialog should be visible on the primary display."
Write-Host "PROGRESS: TRACE branch=layer_selection_dialog"
if ($form.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
  Write-Host "PROGRESS: CANCELLED: Layer selection cancelled."
  exit 2
}
}  # end of "if (-not $usePatternMode)" — GUI selection branch

$layersToFreeze = @($layersToFreezeSet | Sort-Object)
$layersToThaw = @($layersToThawSet | Sort-Object)
$layersToDelete = @($layersToDeleteSet | Sort-Object)
if ($layersToFreeze.Count -eq 0 -and $layersToThaw.Count -eq 0 -and $layersToDelete.Count -eq 0) {
  Write-Host "No layers were queued for freeze, thaw, or delete. Exiting."
  exit
}

# ---------------- 6) UPDATE PHASE (STATE-AWARE, NO COM) ----------------
$updateReport = Join-Path $ToolDir "LayerUpdateReport.tsv"
"DWG`tLayer`tOpType`tExists`tWasCurrent`tWasOff`tWasFrozen`tWasLocked`tAction`tResultFrozen`tSaveStatus" |
  Set-Content -Path $updateReport -Encoding Default

$updateReportForLisp = ($updateReport -replace '\\', '/')

$updateLsp = Join-Path $ToolDir "update_layers.lsp"
$updateLspForLisp = ($updateLsp -replace '\\', '/')

function ConvertTo-LispStringLiteral {
  param([AllowNull()][string]$Value)

  $text = if ($null -eq $Value) { "" } else { [string]$Value }
  $text = $text.Replace('\', '\\').Replace('"', '\"')
  $text = $text.Replace("`r", " ").Replace("`n", " ")
  return '"' + $text + '"'
}

function ConvertTo-LispListItems {
  param([string[]]$Values)

  $items = @(
    $Values |
      Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
      ForEach-Object { ConvertTo-LispStringLiteral $_ }
  )
  if ($items.Count -eq 0) { return "" }
  return ($items -join " ")
}

$lispFreezeList = ConvertTo-LispListItems $layersToFreeze
$lispThawList = ConvertTo-LispListItems $layersToThaw
$lispDeleteList = ConvertTo-LispListItems $layersToDelete

$updateLspContent = @"
(defun _t (b) (if b "T" "F"))

(defun _flags (rec / v)
  (setq v (assoc 70 rec))
  (if v (cdr v) 0)
)

(defun _color62 (rec / v)
  (setq v (assoc 62 rec))
  (if v (cdr v) 0)
)

(defun _frozenp (rec)
  (/= 0 (logand (_flags rec) 1))
)

(defun _lockedp (rec)
  (/= 0 (logand (_flags rec) 4))
)

(defun _offp (rec)
  (< (_color62 rec) 0)
)

(defun _log (f dwg lay opType exists wasCur wasOff wasFroz wasLock action resFroz saveStat / tab)
  (setq tab (chr 9))
  (write-line
    (strcat dwg tab lay tab opType tab exists tab wasCur tab wasOff tab wasFroz tab wasLock tab action tab resFroz tab saveStat)
    f
  )
)

(defun _ensure-temp-current-layer (/ tmp)
  (setq tmp "HEADLESS_TEMP")
  (if (null (tblsearch "LAYER" tmp))
    (command "_.-LAYER" "_New" tmp "")
  )
  (command "_.-LAYER" "_Thaw" tmp "")
  (command "_.-LAYER" "_On" tmp "")
  (command "_.-LAYER" "_Unlock" tmp "")
  (command "_.-LAYER" "_Make" tmp "")
  tmp
)

(defun _set-layer-frozen (layName shouldFreeze / ent rec flags nextFlags nextRec)
  (setq ent (tblobjname "LAYER" layName))
  (if ent
    (progn
      (setq rec (entget ent))
      (setq flags (_flags rec))
      (setq nextFlags (if shouldFreeze (logior flags 1) (- flags (logand flags 1))))
      (setq nextRec
        (if (assoc 70 rec)
          (subst (cons 70 nextFlags) (assoc 70 rec) rec)
          (append rec (list (cons 70 nextFlags)))
        )
      )
      (if (entmod nextRec)
        T
        nil
      )
    )
    nil
  )
)

(defun _is-protected-delete-layer (layName / upper)
  (setq upper (strcase layName))
  (or (= upper "0")
      (= upper "DEFPOINTS")
      (not (null (vl-string-search "|" layName))))
)

(defun _switch-clayer-to-zero (/ ent rec flags nextFlags nextRec col)
  (setq ent (tblobjname "LAYER" "0"))
  (if ent
    (progn
      (setq rec (entget ent))
      (setq flags (_flags rec))
      (setq nextFlags (- flags (logand flags 5)))
      (setq nextRec
        (if (assoc 70 rec)
          (subst (cons 70 nextFlags) (assoc 70 rec) rec)
          (append rec (list (cons 70 nextFlags)))
        )
      )
      (setq col (_color62 nextRec))
      (if (< col 0)
        (setq nextRec (subst (cons 62 (abs col)) (assoc 62 nextRec) nextRec))
      )
      (entmod nextRec)
    )
  )
  (setvar "CLAYER" "0")
)

(defun _unlock-layer-dxf (layName / ent rec flags nextFlags nextRec)
  (setq ent (tblobjname "LAYER" layName))
  (if ent
    (progn
      (setq rec (entget ent))
      (setq flags (_flags rec))
      (setq nextFlags (- flags (logand flags 4)))
      (setq nextRec
        (if (assoc 70 rec)
          (subst (cons 70 nextFlags) (assoc 70 rec) rec)
          (append rec (list (cons 70 nextFlags)))
        )
      )
      (if (entmod nextRec) T nil)
    )
    nil
  )
)

(defun _delete-one (f dwg layName / rec exists wasCur wasOff wasFroz wasLock action deletedAfter)
  (setq rec (tblsearch "LAYER" layName))
  (setq exists (if rec T nil))
  (setq wasCur (if exists (= (strcase layName) (strcase (getvar "CLAYER"))) nil))
  (setq wasOff (if exists (_offp rec) nil))
  (setq wasFroz (if exists (_frozenp rec) nil))
  (setq wasLock (if exists (_lockedp rec) nil))
  (setq action "")

  (cond
    ((not exists)
      (setq action "NOT_FOUND")
      (setq deletedAfter "T")
    )
    ((_is-protected-delete-layer layName)
      (setq action "SKIP_PROTECTED")
      (setq deletedAfter "F")
    )
    (T
      (if wasCur
        (progn
          (_switch-clayer-to-zero)
          (setq action (strcat action "SWITCH_CLAYER;"))
        )
      )
      (if wasLock
        (progn
          (_unlock-layer-dxf layName)
          (setq action (strcat action "UNLOCK_DXF;"))
        )
      )
      (command "_.-LAYDEL" "_Name" layName "")
      (if (= 1 (logand 1 (getvar "CMDACTIVE")))
        (command "_Yes")
      )
      (while (= 1 (logand 1 (getvar "CMDACTIVE"))) (command ""))
      (if (null (tblsearch "LAYER" layName))
        (progn
          (setq action (strcat action "LAYDEL_OK;"))
          (setq deletedAfter "T")
        )
        (progn
          (setq action (strcat action "LAYDEL_FAILED;"))
          (setq deletedAfter "F")
        )
      )
    )
  )

  (_log f dwg layName "DELETE"
    (_t exists) (_t wasCur) (_t wasOff) (_t wasFroz) (_t wasLock)
    action deletedAfter "?"
  )
)

(defun _freeze-one (f dwg layName deleteSet freezeSet / rec exists wasCur wasOff wasFroz wasLock action rec2 resFroz)
  (if (member (strcase layName) deleteSet)
    (progn
      (_log f dwg layName "FREEZE" "?" "?" "?" "?" "?" "CONFLICT_DELETE_WINS" "?" "?")
    )
    (progn
  (setq rec (tblsearch "LAYER" layName))
  (setq exists (if rec T nil))
  (setq wasCur (if exists (= (strcase layName) (strcase (getvar "CLAYER"))) nil))
  (setq wasOff (if exists (_offp rec) nil))
  (setq wasFroz (if exists (_frozenp rec) nil))
  (setq wasLock (if exists (_lockedp rec) nil))
  (setq action "")

  (cond
    ((not exists)
      (setq action "NOT_FOUND")
      (setq resFroz "?")
    )
    (wasFroz
      (setq action "SKIP_ALREADY_FROZEN")
      (setq resFroz "T")
    )
    (T
      (if wasCur (progn (_ensure-temp-current-layer) (setq action (strcat action "SWITCH_CLAYER;"))))
      (if wasLock (setq action (strcat action "PRESERVED_LOCK;")))

      (if (_set-layer-frozen layName T)
        (setq action (strcat action "FREEZE_DXF;"))
        (setq action (strcat action "FREEZE_DXF_FAILED;"))
      )
      (if wasOff (setq action (strcat action "LEFT_OFF;")))

      (setq rec2 (tblsearch "LAYER" layName))
      (setq resFroz (if (and rec2 (_frozenp rec2)) "T" "F"))
    )
  )

  (_log f dwg layName "FREEZE"
    (_t exists) (_t wasCur) (_t wasOff) (_t wasFroz) (_t wasLock)
    action resFroz "?"
  )
    )
  )
)

(defun _thaw-one (f dwg layName deleteSet freezeSet / rec exists wasCur wasOff wasFroz wasLock action rec2 resFroz)
  ;; Defensive: if this layer is also queued for delete or freeze, skip thaw.
  (cond
    ((member (strcase layName) deleteSet)
      (_log f dwg layName "THAW" "?" "?" "?" "?" "?" "CONFLICT_DELETE_WINS" "?" "?")
    )
    ((member (strcase layName) freezeSet)
      (_log f dwg layName "THAW" "?" "?" "?" "?" "?" "CONFLICT_FREEZE_WINS" "?" "?")
    )
    (T
      (setq rec (tblsearch "LAYER" layName))
      (setq exists (if rec T nil))
      (setq wasCur (if exists (= (strcase layName) (strcase (getvar "CLAYER"))) nil))
      (setq wasOff (if exists (_offp rec) nil))
      (setq wasFroz (if exists (_frozenp rec) nil))
      (setq wasLock (if exists (_lockedp rec) nil))
      (setq action "")

      (cond
        ((not exists)
          (setq action "NOT_FOUND")
          (setq resFroz "?")
        )
        ((not wasFroz)
          (setq action "SKIP_ALREADY_THAWED")
          (setq resFroz "F")
        )
        (T
          (if (_set-layer-frozen layName nil)
            (setq action "THAW_DXF;")
            (setq action "THAW_DXF_FAILED;")
          )
          (setq rec2 (tblsearch "LAYER" layName))
          (setq resFroz (if (and rec2 (_frozenp rec2)) "T" "F"))
        )
      )

      (_log f dwg layName "THAW"
        (_t exists) (_t wasCur) (_t wasOff) (_t wasFroz) (_t wasLock)
        action resFroz "?"
      )
    )
  )
)

(defun c:BatchUpdate (/ f dwg deleteList freezeList thawList deleteSet freezeSet saveAfter saveStatus)

  (setvar "CMDECHO" 0)
  (setq dwg (getvar "DWGNAME"))

  (setq f (open "$updateReportForLisp" "a"))
  (if (null f)
    (progn
      (prompt "\\nERROR: Could not open LayerUpdateReport.tsv for append.")
      (if (/= 0 (getvar "DBMOD"))
        (command "_.QUIT" "_Y")
        (command "_.QUIT")
      )
      (princ)
    )
  )

  (setq deleteList (list $lispDeleteList))
  (setq freezeList (list $lispFreezeList))
  (setq thawList (list $lispThawList))

  ;; Filter out empty placeholder from empty lists.
  (setq deleteList (vl-remove "" deleteList))
  (setq freezeList (vl-remove "" freezeList))
  (setq thawList (vl-remove "" thawList))

  ;; Build upper-cased sets for conflict detection.
  (setq deleteSet (mapcar 'strcase deleteList))
  (setq freezeSet (mapcar 'strcase freezeList))

  (foreach layName deleteList
    (_delete-one f dwg layName)
  )

  (foreach layName freezeList
    (_freeze-one f dwg layName deleteSet freezeSet)
  )

  (foreach layName thawList
    (_thaw-one f dwg layName deleteSet freezeSet)
  )

  (command "_.QSAVE")
  (setq saveAfter (getvar "DBMOD"))
  (setq saveStatus (if (= saveAfter 0) "SAVE_OK" (strcat "SAVE_FAILED_DBMOD=" (itoa saveAfter))))

  (_log f dwg "<DWG_SAVE>" "SAVE" "T" "?" "?" "?" "?" "QSAVE" "?" saveStatus)

  (close f)
  (princ)
)

(defun c:BatchUpdateFiles (/)
  (c:BatchUpdate)
  (if (/= 0 (getvar "DBMOD")) (command "_.QUIT" "_Y") (command "_.QUIT"))
  (princ)
)
(princ)
"@
Set-Content -LiteralPath $updateLsp -Value $updateLspContent -Encoding Default

$updateScr = Join-Path $ToolDir "update.scr"
$updateScrLines = @(Get-AcadTrustedLoadScriptLines -LoadLines @("(load `"$updateLspForLisp`")")) + @(
  "(c:BatchUpdateFiles)"
)
Set-Content -LiteralPath $updateScr -Value ($updateScrLines -join "`r`n") -Encoding Default

# ---------------- 7) EXECUTE UPDATES ----------------
# Store the summary log under $ToolDir instead of Desktop so Controlled Folder Access
# or redirected/offline Desktop folders cannot abort a layer update.
$logFile = Join-Path $ToolDir "LayerUpdateLog.txt"
"Starting Update at $(Get-Date)" | Out-File -LiteralPath $logFile
"Files:" | Out-File -LiteralPath $logFile -Append
$files | ForEach-Object { $_ | Out-File -LiteralPath $logFile -Append }
"Layers to delete: $($layersToDelete -join ', ')" | Out-File -LiteralPath $logFile -Append
"Layers to freeze: $($layersToFreeze -join ', ')" | Out-File -LiteralPath $logFile -Append
"Layers to thaw:   $($layersToThaw -join ', ')" | Out-File -LiteralPath $logFile -Append

Write-Host "PROGRESS: Updating $($files.Count) file(s)..."

$outLog = Join-Path $ToolDir "update_batch.out.txt"
$errLog = Join-Path $ToolDir "update_batch.err.txt"
$fileIndex = 0
$MaxUpdateAttemptsPerFile = 2
$failedFiles = @()
$failedDetails = @()
$filesForLispFallback = @($files)

if ($stagedFastWorkerDll -and (Test-Path -LiteralPath $stagedFastWorkerDll -PathType Leaf)) {
  Write-Host "PROGRESS: Fast-updating $($files.Count) file(s)..."
  $fastManifest = Join-Path $ToolDir "fast_layers_manifest.tsv"
  $fastUpdOut = Join-Path $ToolDir "fast_layers_update_out.tsv"
  $fastUpdScr = Join-Path $ToolDir "fast_layers_update.scr"
  $fastUpdOutLog = Join-Path $ToolDir "fast_layers_update.out.txt"
  $fastUpdErrLog = Join-Path $ToolDir "fast_layers_update.err.txt"
  Remove-Item "$fastUpdOut","$fastUpdOut.ready" -ErrorAction SilentlyContinue

  $mLines = New-Object 'System.Collections.Generic.List[string]'
  foreach ($fPath in $files) {
    $mLines.Add("DWG`t$fPath")
    foreach ($l in $layersToDelete) { $mLines.Add("DELETE`t$fPath`t$l") }
    foreach ($l in $layersToFreeze) { $mLines.Add("FREEZE`t$fPath`t$l") }
    foreach ($l in $layersToThaw) { $mLines.Add("THAW`t$fPath`t$l") }
  }
  $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
  [System.IO.File]::WriteAllLines($fastManifest, [string[]]@($mLines | ForEach-Object { $_ }), $utf8NoBom)

  $dllEsc = $stagedFastWorkerDll -replace '\\', '/'
  $fastUpdScrLines = @(Get-AcadTrustedLoadScriptLines -LoadLines @("(command `"_.NETLOAD`" `"$dllEsc`")")) + @(
    "ACIESXLSFASTUPDATE",
    "_.QUIT", "_Y"
  )
  Set-Content -LiteralPath $fastUpdScr -Value ($fastUpdScrLines -join "`r`n") -Encoding ASCII
  $env:ACIES_XLS_UPDATE_MANIFEST = $fastManifest
  $env:ACIES_XLS_UPDATE_OUT = $fastUpdOut
  $fastUpdTimeout = [Math]::Max($ProcessTimeoutSeconds, 60 + 20 * $files.Count)
  $fu = Invoke-AcadCoreBatch -ScriptPath $fastUpdScr -OutLog $fastUpdOutLog -ErrLog $fastUpdErrLog -TimeoutSeconds $fastUpdTimeout
  Remove-Item Env:\ACIES_XLS_UPDATE_MANIFEST,Env:\ACIES_XLS_UPDATE_OUT -ErrorAction SilentlyContinue

  if (-not $fu.TimedOut -and (Test-Path -LiteralPath "$fastUpdOut.ready" -PathType Leaf) -and (Test-Path -LiteralPath $fastUpdOut -PathType Leaf)) {
    $fastRowsByDwg = @{}
    foreach ($line in @(Get-Content -LiteralPath $fastUpdOut -Encoding UTF8)) {
      if ([string]::IsNullOrWhiteSpace($line)) { continue }
      $parts = @($line -split "`t", 7)
      while ($parts.Count -lt 7) { $parts += "" }
      $k = $parts[0].ToLowerInvariant()
      if (-not $fastRowsByDwg.ContainsKey($k)) { $fastRowsByDwg[$k] = New-Object 'System.Collections.Generic.List[object]' }
      $isSave = ($parts[1] -eq "SAVE" -and $parts[2] -eq "<DWG_SAVE>")
      $fastRowsByDwg[$k].Add([pscustomobject]@{
        DWG          = [IO.Path]::GetFileName($parts[0])
        Layer        = $parts[2]
        OpType       = $parts[1]
        Exists       = $parts[3]
        WasCurrent   = "?"
        WasOff       = "?"
        WasFrozen    = "?"
        WasLocked    = "?"
        Action       = $parts[4]
        ResultFrozen = if ($isSave) { "?" } else { $parts[5] }
        SaveStatus   = if ($isSave) { $parts[5] } else { "?" }
      })
    }

    $remaining = New-Object 'System.Collections.Generic.List[string]'
    foreach ($dwgFile in $files) {
      $k = $dwgFile.ToLowerInvariant()
      $rowsForFile = if ($fastRowsByDwg.ContainsKey($k)) { @($fastRowsByDwg[$k] | ForEach-Object { $_ }) } else { @() }
      $v = Test-ManageLayersAttempt -Rows $rowsForFile -FreezeLayers $layersToFreeze -ThawLayers $layersToThaw -DeleteLayers $layersToDelete
      if ($v.Success) {
        "DONE (fast verified): $dwgFile" | Out-File -LiteralPath $logFile -Append
      }
      else {
        $remaining.Add($dwgFile)
      }
    }
    $filesForLispFallback = @($remaining | ForEach-Object { $_ })
  }
}

if ($stagedFastWorkerDll -and (Test-Path -LiteralPath $stagedFastWorkerDll -PathType Leaf)) {
  Remove-Item -LiteralPath $stagedFastWorkerDll -Force -ErrorAction SilentlyContinue
}

foreach ($dwgFile in $filesForLispFallback) {
  $fileIndex++
  $fileSucceeded = $false

  for ($attempt = 1; $attempt -le $MaxUpdateAttemptsPerFile -and -not $fileSucceeded; $attempt++) {
    Write-Host "PROGRESS: Processing $fileIndex of $($files.Count): $([IO.Path]::GetFileName($dwgFile)) (attempt $attempt of $MaxUpdateAttemptsPerFile)"
    if (Test-Path $outLog) { Remove-Item $outLog -Force }
    if (Test-Path $errLog) { Remove-Item $errLog -Force }

    $reportLineCountBefore = Get-TextFileLineCount -Path $updateReport
    $r = Invoke-AcadCore -DwgPath $dwgFile -ScriptPath $updateScr -OutLog $outLog -ErrLog $errLog -TimeoutSeconds $ProcessTimeoutSeconds
    $attemptRows = Get-ManageLayersReportRows -ReportPath $updateReport -SkipLines $reportLineCountBefore
    $verification = Test-ManageLayersAttempt -Rows $attemptRows -FreezeLayers $layersToFreeze -ThawLayers $layersToThaw -DeleteLayers $layersToDelete

    $attemptReason = ""
    if ($r.TimedOut) {
      $attemptReason = "Timed out after $ProcessTimeoutSeconds seconds."
    }
    elseif (-not $verification.Success) {
      $attemptReason = $verification.Reason
    }
    else {
      $fileSucceeded = $true
    }

    if ($fileSucceeded) {
      $displayExitCode = if ($null -eq $r.ExitCode) { "unavailable" } else { [string]$r.ExitCode }
      $successColor = if ($attempt -eq 1 -and $displayExitCode -eq "0") { "Green" } else { "Yellow" }
      Write-Host "    -> Verified OK on attempt $attempt of $MaxUpdateAttemptsPerFile (exit code $displayExitCode)." -ForegroundColor $successColor
      "DONE (verified on attempt $attempt, exit code $displayExitCode): $dwgFile" | Out-File -LiteralPath $logFile -Append
      continue
    }

    if ($attempt -lt $MaxUpdateAttemptsPerFile) {
      Write-Host "PROGRESS: Verification failed for $([IO.Path]::GetFileName($dwgFile)) on attempt $attempt of ${MaxUpdateAttemptsPerFile}: $attemptReason"
      "RETRY ($attempt/$MaxUpdateAttemptsPerFile): $dwgFile :: $attemptReason" | Out-File -LiteralPath $logFile -Append
      Start-Sleep -Seconds 2
      continue
    }

    Write-Host "    -> FAILED verification: $attemptReason" -ForegroundColor Red
    Write-AcadOutputTail -Label ([IO.Path]::GetFileName($dwgFile)) -Paths @($outLog, $errLog)
    "FAILED ($attemptReason): $dwgFile" | Out-File -LiteralPath $logFile -Append
    $failedFiles += $dwgFile
    $failedDetails += [pscustomobject]@{
      Path   = $dwgFile
      Reason = $attemptReason
    }
  }
}

if ($failedFiles.Count -gt 0) {
  $failureSummary = "$($failedFiles.Count) of $($files.Count) file(s) failed to verify layer updates."
  $firstFailure = @($failedDetails | Select-Object -First 1)
  if ($firstFailure.Count -gt 0) {
    $firstFailureName = [IO.Path]::GetFileName([string]$firstFailure[0].Path)
    $firstFailureReason = [string]$firstFailure[0].Reason
    if (-not [string]::IsNullOrWhiteSpace($firstFailureName)) {
      $failureSummary = "$failureSummary First failure: $firstFailureName :: $firstFailureReason"
    }
  }
  Write-Host "PROGRESS: ERROR: $failureSummary"
}
else {
  Write-Host "PROGRESS: Successfully updated $($files.Count) drawing(s)."
}

if ($files.Count -gt 0) {
  $outputFolder = Split-Path -Parent $files[0]
  if (-not [string]::IsNullOrWhiteSpace($outputFolder)) {
    Write-Host "PROGRESS: OUTPUT_FOLDER: $outputFolder"
  }
}

Write-Host "Done."
Write-Host "Report: $updateReport"
Write-Host "Logs: $ToolDir"
Write-Host "Summary log: $logFile"
if ($failedFiles.Count -gt 0) {
  exit 1
}
exit 0
