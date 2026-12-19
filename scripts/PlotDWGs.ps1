param(
  [string]$AcadCore,
  $AutoDetectPaperSize = "true",
  $AutoAcceptDetectedPaperSize = "false",
  [string]$PaperSize = "",
  [int]$ShrinkPercent = 100,
  $StripPdfLayers = "true",
  $RefreshExcelOleLinks = "true",
  $PlotModelExtents = "false",
  [string]$FilesListPath = "",
  [string]$DefaultDirectory = ""
)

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

# Keep toggle parameters untyped: a [string] constraint would coerce the
# normalized $false back to "False", which is truthy in PowerShell conditions.
$AutoDetectPaperSize = Convert-ToBool $AutoDetectPaperSize $true
$AutoAcceptDetectedPaperSize = Convert-ToBool $AutoAcceptDetectedPaperSize $false
$StripPdfLayers = Convert-ToBool $StripPdfLayers $true
$RefreshExcelOleLinks = Convert-ToBool $RefreshExcelOleLinks $true
$PlotModelExtents = Convert-ToBool $PlotModelExtents $false

function Ensure-WinFormsAssemblies {
  Add-Type -AssemblyName System.Windows.Forms
  Add-Type -AssemblyName System.Drawing
}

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

function Resolve-DialogInitialDirectory {
  param(
    [string]$CandidatePath,
    [string]$FallbackPath = ""
  )

  if ([string]::IsNullOrWhiteSpace($CandidatePath)) { return $FallbackPath }
  $resolvedPath = $CandidatePath.Trim()
  if (Test-Path -LiteralPath $resolvedPath -PathType Leaf) {
    $resolvedPath = Split-Path -Path $resolvedPath -Parent
  }
  if (-not [string]::IsNullOrWhiteSpace($resolvedPath) -and (Test-Path -LiteralPath $resolvedPath -PathType Container)) {
    return $resolvedPath
  }
  return $FallbackPath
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

function Show-DwgFileSelectionPrompt {
  # Automated runs (tests, CI) set ACIES_NONINTERACTIVE=1. Nobody can answer a
  # picker there, and it would open in the last folder PowerShell used.
  if ($env:ACIES_NONINTERACTIVE -eq '1') {
    Write-Host "PROGRESS: Skipped the file picker because ACIES_NONINTERACTIVE is set."
    return $null
  }
  # The picker runs inside a hidden-console child process, so a bare
  # OpenFileDialog.ShowDialog() has no owner window and Windows refuses to pull
  # it in front of the app that launched it. The dialog then sits behind the
  # main window while the tool looks frozen. Owning it with a TopMost form keeps
  # it visible and gives the user a taskbar entry to get back to.
  $promptForm = New-Object System.Windows.Forms.Form
  $promptForm.Text = "Select DWG file(s) to plot"
  $promptForm.StartPosition = "Manual"
  $promptForm.Size = New-Object System.Drawing.Size(560, 190)
  $promptForm.MinimumSize = New-Object System.Drawing.Size(560, 190)
  $promptForm.MaximumSize = New-Object System.Drawing.Size(560, 190)
  $promptForm.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
  $promptForm.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::Font
  $promptForm.MaximizeBox = $false
  $promptForm.MinimizeBox = $false
  $promptForm.TopMost = $true
  $promptForm.ShowInTaskbar = $true
  $promptForm.WindowState = [System.Windows.Forms.FormWindowState]::Normal
  Move-FormToPrimaryScreen $promptForm

  $lblPrompt = New-Object System.Windows.Forms.Label
  $lblPrompt.Text = "Choose one or more DWG files to publish. This window stays on top until files are selected or you exit."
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
  $dlg.Title = "Select DWG file(s) to plot"
  $dlg.Filter = "DWG files (*.dwg)|*.dwg|All files (*.*)|*.*"
  $dlg.Multiselect = $true
  $dlg.CheckFileExists = $true
  $dlg.CheckPathExists = $true
  $dlg.RestoreDirectory = $true
  $dlg.InitialDirectory = Resolve-DialogInitialDirectory `
    -CandidatePath $DefaultDirectory `
    -FallbackPath ([Environment]::GetFolderPath("Desktop"))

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
        Move-FormToPrimaryScreen $promptForm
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

function Convert-ToLispPath {
  param([string]$PathValue)
  if ([string]::IsNullOrWhiteSpace($PathValue)) { return "" }
  return ($PathValue -replace '\\', '/')
}

function Convert-ToLispQuotedList {
  param([string[]]$Values)
  $cleanValues = @(
    $Values |
      Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
      Select-Object -Unique
  )
  if ($cleanValues.Count -eq 0) {
    return '"ctextapp.arx"'
  }
  return ($cleanValues | ForEach-Object { '"' + ($_ -replace '"', '\"') + '"' }) -join " "
}

function Convert-ToSafeFileStem {
  param([string]$Value)

  if ([string]::IsNullOrWhiteSpace($Value)) { return "" }
  $safeStem = $Value.Trim()
  foreach ($invalidChar in [System.IO.Path]::GetInvalidFileNameChars()) {
    $safeStem = $safeStem.Replace([string]$invalidChar, " ")
  }
  $safeStem = ($safeStem -replace '\s+', ' ').Trim()
  return $safeStem.TrimEnd([char[]]@('.', ' '))
}

function Get-MaxPdfFileNameLengthForDirectory {
  param(
    [string]$OutputDirectory,
    [int]$MaxFullPathLength = 240
  )

  if ([string]::IsNullOrWhiteSpace($OutputDirectory)) { return 0 }
  $normalizedDirectory = $OutputDirectory.TrimEnd([char[]]@('\', '/'))
  $maxFileNameLength = $MaxFullPathLength - $normalizedDirectory.Length - 1
  if ($maxFileNameLength -lt 1) { return 1 }
  return $maxFileNameLength
}

function Convert-ToSafePdfFileName {
  param(
    [string]$BaseName,
    [string]$FallbackName = "combined.pdf",
    [int]$MaxFileNameLength = 0,
    [string]$PreserveSuffix = ""
  )

  if ([string]::IsNullOrWhiteSpace($BaseName)) { return $FallbackName }
  $safeName = Convert-ToSafeFileStem -Value $BaseName
  if ([string]::IsNullOrWhiteSpace($safeName)) { return $FallbackName }

  $extension = ".pdf"
  $fileName = "$safeName$extension"
  if ($MaxFileNameLength -gt 0 -and $fileName.Length -gt $MaxFileNameLength) {
    $safeSuffix = Convert-ToSafeFileStem -Value $PreserveSuffix
    $suffixPart = ""
    $prefixPart = $safeName

    if (-not [string]::IsNullOrWhiteSpace($safeSuffix)) {
      $suffixPart = " - $safeSuffix"
      if ($prefixPart.EndsWith($suffixPart, [System.StringComparison]::OrdinalIgnoreCase)) {
        $prefixPart = $prefixPart.Substring(0, $prefixPart.Length - $suffixPart.Length)
        $prefixPart = $prefixPart.TrimEnd([char[]]@('.', ' ', '-'))
      }
    }

    $ellipsis = "..."
    $reservedLength = $ellipsis.Length + $suffixPart.Length + $extension.Length
    $maxPrefixLength = $MaxFileNameLength - $reservedLength
    if ($maxPrefixLength -gt 0) {
      if ($prefixPart.Length -gt $maxPrefixLength) {
        $prefixPart = $prefixPart.Substring(0, $maxPrefixLength)
      }
      $prefixPart = $prefixPart.TrimEnd([char[]]@('.', ' ', '-'))
      if (-not [string]::IsNullOrWhiteSpace($prefixPart)) {
        return "$prefixPart$ellipsis$suffixPart$extension"
      }
    }

    return $FallbackName
  }

  return $fileName
}

function Get-ToolOutputSummary {
  param(
    [object[]]$Output,
    [string]$DefaultMessage = "See _BatchPlotLog.txt for details."
  )

  $lines = @(
    $Output |
      ForEach-Object { [string]$_ } |
      Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
  )
  if ($lines.Count -eq 0) { return $DefaultMessage }

  $summary = $lines |
    Where-Object { $_ -match '(?i)(critical error|error|failed|cannot open|traceback|no pages)' } |
    Select-Object -First 1
  if ([string]::IsNullOrWhiteSpace($summary)) {
    $summary = $lines | Select-Object -Last 1
  }
  if ($summary.Length -gt 260) {
    $summary = "$($summary.Substring(0, 257).TrimEnd())..."
  }
  return $summary
}

function Resolve-CombinedPdfName {
  param(
    [string]$DwgPath,
    [string]$OutputDirectory = "",
    [int]$MaxFullPathLength = 240
  )

  $fallbackName = "combined.pdf"
  if ([string]::IsNullOrWhiteSpace($DwgPath)) { return $fallbackName }

  try {
    $dwgItem = Get-Item -LiteralPath $DwgPath -ErrorAction Stop
  }
  catch {
    return $fallbackName
  }

  $parentDir = $dwgItem.Directory
  if ($null -eq $parentDir -or $null -eq $parentDir.Parent) {
    return $fallbackName
  }

  $projectDir = $parentDir.Parent
  $projectName = ($projectDir.Name -replace '^\s*\d{5,}\s*[-_.]*\s*', '').Trim()
  if ([string]::IsNullOrWhiteSpace($projectName)) {
    $projectName = $projectDir.Name
  }

  $rawName = "$projectName - $($parentDir.Name)"
  $maxFileNameLength = Get-MaxPdfFileNameLengthForDirectory -OutputDirectory $OutputDirectory -MaxFullPathLength $MaxFullPathLength
  return Convert-ToSafePdfFileName -BaseName $rawName -FallbackName $fallbackName -MaxFileNameLength $maxFileNameLength -PreserveSuffix $parentDir.Name
}

# --- SCRIPT CONFIGURATION ---
. (Join-Path $PSScriptRoot 'AutoCadDiscovery.ps1')
# Logic to find AutoCAD Core Console
if ($AcadCore -and (Test-Path -LiteralPath $AcadCore)) {
  $acadCore = $AcadCore
  Write-Host "PROGRESS: Using specified AutoCAD Core Console: $AcadCore"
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

# Interpreter for the PDF helper scripts. The app sets ACIES_PDF_PYTHON to its own
# Python (source runs) or to the bundled acies-pdf-tools.exe (installed app), so the
# helpers do not need a Python on the user's PATH. When unset (e.g. standalone run),
# probe the bundled acies-pdf-tools.exe beside the app before falling back to "python".
$pythonExecutable = "python"
$envPdfPython = ([string]$env:ACIES_PDF_PYTHON).Trim().Trim('"')
if ($envPdfPython -and (Test-Path -LiteralPath $envPdfPython -PathType Leaf)) {
  $pythonExecutable = $envPdfPython
}
elseif (-not [string]::IsNullOrWhiteSpace($PSScriptRoot)) {
  $appParent = Split-Path -Path (Split-Path -Path $PSScriptRoot -Parent) -Parent
  if ($appParent) {
    $bundledHelper = Join-Path $appParent "acies-pdf-tools.exe"
    if (Test-Path -LiteralPath $bundledHelper -PathType Leaf) {
      $pythonExecutable = $bundledHelper
    }
  }
}
$MaxCombinedPdfFullPathLength = 240

# --- DEFINE AVAILABLE PAPER SIZES ---
$paperSizes = @(
  "ARCH full bleed E (36.00 x 48.00 Inches)",
  "ARCH full bleed E1 (30.00 x 42.00 Inches)",
  "ARCH full bleed D (24.00 x 36.00 Inches)",
  "ANSI full bleed D (22.00 x 34.00 Inches)",
  "ARCH full bleed C (18.00 x 24.00 Inches)",
  "ANSI full bleed C (17.00 x 22.00 Inches)",
  "ANSI full bleed B (11.00 x 17.00 Inches)",
  "ANSI full bleed A (8.50 x 11.00 Inches)"
)

# --- SCRIPT AND PYTHON VALIDATION ---
# Get the directory where this script is located
$scriptRoot = $PSScriptRoot
$pythonScriptPath = Join-Path $scriptRoot "merge_pdfs.py"
$detectSizeScriptPath = Join-Path $scriptRoot "detect_pdf_size.py"
$shrinkScriptPath = Join-Path $scriptRoot "shrink_pdf.py"
$stripPdfLayersScriptPath = Join-Path $scriptRoot "strip_pdf_layers.py"
# Check if the Python script exists
if (-not (Test-Path -LiteralPath $pythonScriptPath -PathType Leaf)) {
  Write-Host "PROGRESS: ERROR: 'merge_pdfs.py' not found."
  exit 1
}
if ($StripPdfLayers -and -not (Test-Path -LiteralPath $stripPdfLayersScriptPath -PathType Leaf)) {
  Write-Host "PROGRESS: ERROR: 'strip_pdf_layers.py' not found."
  exit 1
}
# Verify the interpreter: avoid Get-Command wildcard issues on verified file paths,
# and reject the Windows Store python.exe alias stub on machines without Python.
$pythonAvailable = $false
if (Test-Path -LiteralPath $pythonExecutable -PathType Leaf) {
  $pythonAvailable = $true
}
else {
  $pythonCheck = Get-Command $pythonExecutable -CommandType Application -ErrorAction SilentlyContinue |
    Where-Object { $_.Source -and $_.Source -notlike '*\Microsoft\WindowsApps\*' } |
    Select-Object -First 1
  if ($pythonCheck) {
    $pythonExecutable = $pythonCheck.Source
    $pythonAvailable = $true
  }
}
if (-not $pythonAvailable) {
  Write-Host "PROGRESS: ERROR: Python executable ('$pythonExecutable') not found in PATH. Reinstall ACIES Scheduler, which includes the PDF tools this step needs."
  exit 1
}
function Format-WindowsCommandLineArgument {
  param([string]$Value)

  if ($null -eq $Value -or $Value.Length -eq 0) { return '""' }
  if ($Value -notmatch '[\s"]') { return $Value }
  $escaped = $Value -replace '(\\*)"', '$1$1\"'
  $escaped = $escaped -replace '(\\+)$', '$1$1'
  return '"' + $escaped + '"'
}

# Relaunch in STA mode for the file picker dialog to work correctly
if ([System.Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') {
  $ps = (Get-Process -Id $PID).Path
  $argsList = @("-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", $PSCommandPath)
  if ($AcadCore) { $argsList += @("-AcadCore", $AcadCore) }
  if ($PSBoundParameters.ContainsKey('AutoDetectPaperSize')) {
    $argsList += @("-AutoDetectPaperSize", $AutoDetectPaperSize)
  }
  if ($PSBoundParameters.ContainsKey('AutoAcceptDetectedPaperSize')) {
    $argsList += @("-AutoAcceptDetectedPaperSize", $AutoAcceptDetectedPaperSize)
  }
  if ($PSBoundParameters.ContainsKey('PaperSize') -and -not [string]::IsNullOrWhiteSpace($PaperSize)) {
    $argsList += @("-PaperSize", $PaperSize)
  }
  if ($PSBoundParameters.ContainsKey('ShrinkPercent')) {
    $argsList += @("-ShrinkPercent", $ShrinkPercent)
  }
  if ($PSBoundParameters.ContainsKey('StripPdfLayers')) {
    $argsList += @("-StripPdfLayers", $StripPdfLayers)
  }
  if ($PSBoundParameters.ContainsKey('RefreshExcelOleLinks')) {
    $argsList += @("-RefreshExcelOleLinks", $RefreshExcelOleLinks)
  }
  if ($PSBoundParameters.ContainsKey('PlotModelExtents')) {
    $argsList += @("-PlotModelExtents", $PlotModelExtents)
  }
  if ($PSBoundParameters.ContainsKey('FilesListPath') -and -not [string]::IsNullOrWhiteSpace($FilesListPath)) {
    $argsList += @("-FilesListPath", $FilesListPath)
  }
  if ($PSBoundParameters.ContainsKey('DefaultDirectory') -and -not [string]::IsNullOrWhiteSpace($DefaultDirectory)) {
    $argsList += @("-DefaultDirectory", $DefaultDirectory)
  }
  $argumentString = ($argsList | ForEach-Object { Format-WindowsCommandLineArgument ([string]$_) }) -join ' '
  $child = Start-Process -FilePath $ps -ArgumentList $argumentString -Wait -PassThru
  exit $child.ExitCode
}
# Validate that accoreconsole.exe exists
if ([string]::IsNullOrEmpty($acadCore) -or -not (Test-Path -LiteralPath $acadCore)) {
  Write-Host "PROGRESS: ERROR: AutoCAD Core Console (2020 or newer) was not found."
  Write-Host "Choose your AutoCAD installation in the app's Settings."
  exit 1
}

$arcAlignedTextSupportCandidates = [System.Collections.Generic.List[string]]::new()
$acadInstallDir = Split-Path -Path $acadCore -Parent
$fullAcadExe = if ([string]::IsNullOrWhiteSpace($acadInstallDir)) {
  ""
} else {
  Join-Path $acadInstallDir "acad.exe"
}
if (-not [string]::IsNullOrWhiteSpace($acadInstallDir)) {
  $candidateFromExpress = Join-Path $acadInstallDir "Express\ctextapp.arx"
  $candidateFromRoot = Join-Path $acadInstallDir "ctextapp.arx"
  foreach ($candidate in @($candidateFromExpress, $candidateFromRoot)) {
    if (-not [string]::IsNullOrWhiteSpace($candidate)) {
      [void]$arcAlignedTextSupportCandidates.Add($candidate)
    }
  }
}
[void]$arcAlignedTextSupportCandidates.Add("ctextapp.arx")
$arcAlignedTextSupportCandidates = @(
  $arcAlignedTextSupportCandidates |
    Where-Object { $_ -and $_.Trim() } |
    Select-Object -Unique
)
$arcAlignedTextSupportCandidatesForLisp = @(
  $arcAlignedTextSupportCandidates | ForEach-Object { Convert-ToLispPath $_ }
)
$lispArcAlignedTextSupportCandidates = Convert-ToLispQuotedList $arcAlignedTextSupportCandidatesForLisp
$arcAlignedTextFailureMarker = "ACIES_ERROR: ARCALIGNEDTEXT_NOT_SUPPORTED"
$arcCheckPresentMarker = "ACIES_ARC_CHECK:PRESENT"
$arcCheckAbsentMarker = "ACIES_ARC_CHECK:ABSENT"
$arcModuleLoadSuccessMarker = "ACIES_ARC_MODULE_LOAD:SUCCESS"
$arcModuleLoadFailedMarker = "ACIES_ARC_MODULE_LOAD:FAILED"
$arcModuleLoadSkippedMarker = "ACIES_ARC_MODULE_LOAD:SKIPPED"
$plotDecisionContinueMarker = "ACIES_PLOT_DECISION:CONTINUE"
$plotDecisionSkipMarker = "ACIES_PLOT_DECISION:SKIP"
$plotDecisionRefreshOleMarker = "ACIES_PLOT_DECISION:REFRESH_OLE"
$preflightErrorMarker = "ACIES_PREFLIGHT_ERROR"
$oleCheckPresentMarker = "ACIES_OLE_CHECK:PRESENT"
$oleCheckAbsentMarker = "ACIES_OLE_CHECK:ABSENT"
$oleCheckErrorMarker = "ACIES_OLE_CHECK:ERROR"
$oleRefreshRequiredMarker = "ACIES_OLE_REFRESH:REQUIRED"
$layoutOrderMarker = "ACIES_LAYOUT_ORDER:"
Write-Host "PROGRESS: ARCALIGNEDTEXT module candidates: $($arcAlignedTextSupportCandidates -join '; ')"

function Test-DwgOpenInAutoCad {
  # AutoCAD holds <drawing>.dwl and .dwl2 open without sharing for as long as the
  # drawing is open in a session. A lock file left behind by a crash or a killed
  # session can still be opened, so only a refused open counts as "in use".
  param([string]$DwgPath)

  foreach ($lockExtension in @(".dwl", ".dwl2")) {
    $lockPath = [System.IO.Path]::ChangeExtension($DwgPath, $lockExtension)
    if (-not (Test-Path -LiteralPath $lockPath -PathType Leaf)) { continue }
    try {
      $lockStream = [System.IO.File]::Open(
        $lockPath,
        [System.IO.FileMode]::Open,
        [System.IO.FileAccess]::ReadWrite,
        [System.IO.FileShare]::None)
      $lockStream.Dispose()
    }
    catch [System.IO.IOException] {
      return $true
    }
    catch {
      # Not conclusive (for example, no permission to open it); keep checking.
    }
  }
  return $false
}

# Linked Excel tables (panel schedules) come from workbooks at the top of the
# discipline folder, for example Electrical\<ProjectNumber> Panels.xls.
$excelWorkbookExtensions = @(".xls", ".xlsx", ".xlsm", ".xlsb")
$disciplineFolderNames = @("Electrical", "Mechanical", "Plumbing")
# A workbook saved this soon before the drawing is too close to call.
$excelLinkCloseCallSeconds = 120

function Resolve-DisciplineFolder {
  # The nearest folder above the drawing named for a discipline, or the
  # drawing's own folder when it is not inside one.
  param([string]$DwgPath)

  $dwgFolder = Split-Path -Path $DwgPath -Parent
  $candidate = $dwgFolder
  while (-not [string]::IsNullOrWhiteSpace($candidate)) {
    if ($disciplineFolderNames -contains (Split-Path -Path $candidate -Leaf)) { return $candidate }
    $parent = Split-Path -Path $candidate -Parent
    if ($parent -eq $candidate) { break }
    $candidate = $parent
  }
  return $dwgFolder
}

function Get-ExcelLinkFreshness {
  # Decides whether a drawing's linked Excel content needs the full AutoCAD
  # refresh: "refresh" when a discipline-folder workbook was saved after the
  # drawing, "skip" when every workbook is clearly older, and "unsure" when the
  # timestamps cannot settle it (no workbook, one open in Excel, close saves).
  # Only "skip" avoids the refresh; the user already chose to refresh links.
  param([string]$DwgPath)

  $dwgItem = Get-Item -LiteralPath $DwgPath
  $folder = Resolve-DisciplineFolder -DwgPath $DwgPath
  $result = [pscustomobject]@{
    Decision = "unsure"
    Reason = ""
    Folder = $folder
    DwgSavedAt = $dwgItem.LastWriteTime
    Workbook = $null
  }

  try {
    # -Force includes Excel's hidden ~$ lock files.
    $folderItems = @(Get-ChildItem -LiteralPath $folder -File -Force -ErrorAction Stop)
  }
  catch {
    $result.Reason = "Could not read $folder to check its Excel workbooks."
    return $result
  }

  $workbooks = @($folderItems | Where-Object {
      ($excelWorkbookExtensions -contains $_.Extension.ToLowerInvariant()) -and -not $_.Name.StartsWith('~$')
    })
  if ($workbooks.Count -eq 0) {
    $result.Reason = "No Excel workbook was found in $folder, so there is nothing to compare the drawing against."
    return $result
  }
  $result.Workbook = $workbooks | Sort-Object LastWriteTime -Descending | Select-Object -First 1

  # Excel keeps "~$<name>" beside an open workbook (Word-style names drop the
  # first two characters). Full AutoCAD only reads the saved file on disk, so an
  # open workbook still follows the on-disk timestamps (while noting it is open).
  $lockNames = @($folderItems | Where-Object { $_.Name.StartsWith('~$') } | ForEach-Object { $_.Name.Substring(2) })
  $openWorkbooks = @($workbooks | Where-Object {
      ($lockNames -contains $_.Name) -or ($_.Name.Length -gt 2 -and $lockNames -contains $_.Name.Substring(2))
    })
  $openNote = if ($openWorkbooks.Count -gt 0) {
    "$($openWorkbooks[0].Name) appears to be open in Excel (save it first if you made edits). "
  } else {
    ""
  }

  $workbookLeadSeconds = ($result.Workbook.LastWriteTime - $dwgItem.LastWriteTime).TotalSeconds
  if ($workbookLeadSeconds -gt 0) {
    $result.Decision = "refresh"
    $result.Reason = "${openNote}$($result.Workbook.Name) was saved after the drawing."
  }
  elseif (-$workbookLeadSeconds -lt $excelLinkCloseCallSeconds) {
    $result.Reason = "${openNote}$($result.Workbook.Name) was saved less than two minutes before the drawing, so it is unclear whether the drawing picked up the change."
  }
  else {
    $result.Decision = "skip"
    $result.Reason = "${openNote}$($result.Workbook.Name) has not changed since the drawing was last saved."
  }
  return $result
}

function Invoke-FullAutoCadOleRefresh {
  param(
    [string]$AcadExe,
    [string]$DwgPath,
    [string]$LogFile,
    [int]$TimeoutSeconds = 180,
    [int]$RefreshWaitSeconds = 15
  )

  if ([string]::IsNullOrWhiteSpace($AcadExe) -or -not (Test-Path -LiteralPath $AcadExe -PathType Leaf)) {
    return [pscustomobject]@{
      Status = "unavailable"
      Message = "Full AutoCAD executable was not found beside the selected Core Console."
    }
  }

  $dwgItem = Get-Item -LiteralPath $DwgPath
  if ($dwgItem.IsReadOnly) {
    return [pscustomobject]@{
      Status = "read_only"
      Message = "The drawing is read-only and cannot be saved after refreshing linked Excel content."
    }
  }

  # A second AutoCAD session opening a drawing that is already open stops at the
  # "drawing in use" prompt, which nobody can answer in a hidden window.
  if (Test-DwgOpenInAutoCad -DwgPath $DwgPath) {
    return [pscustomobject]@{
      Status = "in_use"
      Message = "The drawing is open in AutoCAD, so its linked Excel content cannot be refreshed. Save and close it, then publish again (or turn off the Excel refresh option to publish what is saved)."
    }
  }

  $refreshId = [guid]::NewGuid().ToString("N")
  $refreshScript = Join-Path $env:TEMP "acies_refresh_ole_$refreshId.scr"
  $refreshCompleteMarker = Join-Path $env:TEMP "acies_refresh_ole_$refreshId.complete"
  $refreshCompleteMarkerForLisp = Convert-ToLispPath $refreshCompleteMarker
  $refreshWaitMilliseconds = [Math]::Max(1, [Math]::Min(30, $RefreshWaitSeconds)) * 1000
  # Full AutoCAD reports DXF group 71 correctly (1 = linked), unlike Core Console,
  # so it can tell a linked table from an embedded one. Embedded-only drawings are
  # left unsaved. The marker's second line records how many linked items it found.
  # Scripts already use command-line file prompts. Leave FILEDIA/CMDDIA alone:
  # both are registry-backed, and a timeout can terminate this hidden session.
  $scriptContent = @"
(setq aciesLinkedOle (ssget "_X" '((0 . "OLE2FRAME") (71 . 1))))
(setq aciesOleSaved (if aciesLinkedOle (progn (command "_.DELAY" $refreshWaitMilliseconds) (command "_.REGENALL") (command "_.DELAY" 2000) (command "_.QSAVE") (= 0 (getvar "DBMOD"))) T))
(progn (setq aciesOleRefreshMarker (open "$refreshCompleteMarkerForLisp" "w")) (if aciesOleRefreshMarker (progn (write-line "ACIES_OLE_REFRESH:COMPLETE" aciesOleRefreshMarker) (write-line (strcat "LINKED=" (itoa (if aciesLinkedOle (sslength aciesLinkedOle) 0))) aciesOleRefreshMarker) (write-line (strcat "SAVED=" (if aciesOleSaved "1" "0")) aciesOleRefreshMarker) (close aciesOleRefreshMarker))))
(if (/= 0 (getvar "DBMOD")) (command "_.QUIT" "_Y") (command "_.QUIT"))
"@

  try {
    Set-Content -Encoding Default -LiteralPath $refreshScript -Value $scriptContent
    $argumentLine = ('"{0}" /nologo /nohardware /nossm /b "{1}"' -f $DwgPath, $refreshScript)
    "OLE_REFRESH_COMMAND: $AcadExe $argumentLine" | Out-File -LiteralPath $LogFile -Append
    "OLE_REFRESH_WAIT_SECONDS: $RefreshWaitSeconds" | Out-File -LiteralPath $LogFile -Append

    $process = Start-Process -FilePath $AcadExe `
      -ArgumentList $argumentLine `
      -PassThru `
      -WorkingDirectory (Split-Path -Path $AcadExe -Parent) `
      -WindowStyle Hidden

    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
      try { $process.Kill() } catch {}
      try { $null = $process.WaitForExit() } catch {}
      return [pscustomobject]@{
        Status = "timeout"
        Message = "Full AutoCAD did not finish the OLE refresh within $TimeoutSeconds seconds."
      }
    }

    if ($process.ExitCode -ne 0) {
      return [pscustomobject]@{
        Status = "failed"
        Message = "Full AutoCAD exited with code $($process.ExitCode) while refreshing linked Excel content."
      }
    }

    if (-not (Test-Path -LiteralPath $refreshCompleteMarker -PathType Leaf)) {
      return [pscustomobject]@{
        Status = "incomplete"
        Message = "Full AutoCAD exited without confirming that the drawing was opened, refreshed, and saved."
      }
    }

    $linkedCount = 0
    $oleSaved = $true
    $markerText = Get-Content -LiteralPath $refreshCompleteMarker -Raw -ErrorAction SilentlyContinue
    if ($markerText -match 'LINKED=(\d+)') { $linkedCount = [int]$Matches[1] }
    if ($markerText -match 'SAVED=([01])') { $oleSaved = ($Matches[1] -eq '1') }
    if ($linkedCount -eq 0) {
      return [pscustomobject]@{
        Status = "success"
        Message = "Full AutoCAD found no linked Excel objects (only embedded or static ones), so the drawing was left unchanged."
      }
    }
    if (-not $oleSaved) {
      return [pscustomobject]@{
        Status = "save_failed"
        Message = "Full AutoCAD refreshed $linkedCount linked Excel object(s), but QSAVE did not save the drawing (unsaved changes remained)."
      }
    }
    return [pscustomobject]@{
      Status = "success"
      Message = "$linkedCount linked Excel object(s) were given time to refresh in full AutoCAD and the drawing was saved."
    }
  }
  catch {
    return [pscustomobject]@{
      Status = "failed"
      Message = "Could not refresh linked Excel OLE content: $($_.Exception.Message)"
    }
  }
  finally {
    foreach ($tempPath in @($refreshScript, $refreshCompleteMarker)) {
      if (Test-Path -LiteralPath $tempPath -PathType Leaf) {
        Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
      }
    }
  }
}

Ensure-WinFormsAssemblies

# --- Resolve DWG files: prefer preselected list, otherwise prompt ---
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
  Write-Host "PROGRESS: File selection dialog should be visible on the primary display."
  [System.Windows.Forms.Application]::EnableVisualStyles()

  $selectedDwgFiles = Show-DwgFileSelectionPrompt
  if (-not $selectedDwgFiles -or $selectedDwgFiles.Count -eq 0) {
    Write-Host "PROGRESS: CANCELLED: No files selected."; exit 2
  }
  $files = $selectedDwgFiles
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

# --- Detect paper size from existing project PDFs ---
$explicitPaperSize = if ($null -ne $PaperSize) { $PaperSize.Trim() } else { "" }
$detectedPaperSize = ""
$detectionStatus = "not_checked"
if (-not [string]::IsNullOrWhiteSpace($explicitPaperSize)) {
  Write-Host "PROGRESS: Using selected paper size: $explicitPaperSize"
  $detectionStatus = "selected"
}
elseif ($AutoDetectPaperSize) {
  if (Test-Path -LiteralPath $detectSizeScriptPath) {
    Write-Host "PROGRESS: Detecting paper size from existing PDFs..."
    try {
      # PowerShell passes a string argument with spaces intact. Adding literal
      # quote characters here prevents the detector from resolving the project.
      $detectOutput = & $pythonExecutable $detectSizeScriptPath ([string]$files[0]) 2>&1

      # Check if there was an error (stderr output will be error records)
      $errorOutput = $detectOutput | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] }
      $stdOutput = $detectOutput | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] }

      if ($stdOutput) {
        $detectedPaperSize = ($stdOutput | Out-String).Trim()
      }

      if ($detectedPaperSize -and ($paperSizes -contains $detectedPaperSize)) {
        Write-Host "PROGRESS: Detected paper size: $detectedPaperSize"
        $detectionStatus = "detected"
      } else {
        if ($detectedPaperSize) {
          Write-Host "PROGRESS: Detected an unsupported paper size: $detectedPaperSize"
          $detectedPaperSize = ""
        }
        if ($errorOutput) {
          Write-Host "PROGRESS: Detection error: $($errorOutput | Out-String)"
        }
        Write-Host "PROGRESS: No matching paper size found in project PDFs."
        $detectionStatus = "no_match"
      }
    }
    catch {
      Write-Host "PROGRESS: Could not detect paper size: $_"
      $detectionStatus = "error"
      $detectedPaperSize = ""
    }
  } else {
    Write-Host "PROGRESS: Detection script not found at: $detectSizeScriptPath"
    $detectionStatus = "script_missing"
  }
}
else {
  Write-Host "PROGRESS: Auto-detect disabled. Please enter paper size manually."
  $detectionStatus = "disabled"
}

# --- Automatically accept a valid detected size or ask the user for one ---
$selectedPaperSize = ""
if (-not [string]::IsNullOrWhiteSpace($explicitPaperSize)) {
  $selectedPaperSize = $explicitPaperSize
  Write-Host "PROGRESS: TRACE branch=paper_size_preselected"
}
elseif ($AutoAcceptDetectedPaperSize -and $detectionStatus -eq "detected" -and $detectedPaperSize) {
  $selectedPaperSize = $detectedPaperSize
  Write-Host "PROGRESS: Automatically using detected paper size: $selectedPaperSize"
  Write-Host "PROGRESS: TRACE branch=paper_size_auto_accepted"
}
else {
if ($AutoAcceptDetectedPaperSize) {
  Write-Host "PROGRESS: Automatic paper-size selection unavailable ($detectionStatus). Please enter or select a paper size."
  Write-Host "PROGRESS: INPUT_REQUIRED: PAPER_SIZE"
}

# --- Let the user select/confirm a paper size ---
if ($env:ACIES_NONINTERACTIVE -eq '1') {
  Write-Host "PROGRESS: ERROR: Paper size could not be detected in non-interactive mode."
  exit 1
}

$form = New-Object System.Windows.Forms.Form
$form.Text = "Select Paper Size"
$form.Size = New-Object System.Drawing.Size(450, 200)
$form.StartPosition = "Manual"
$form.TopMost = $true
$form.ShowInTaskbar = $true
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.WindowState = [System.Windows.Forms.FormWindowState]::Normal
Move-FormToPrimaryScreen $form

# Status label to show detection result
$statusLabel = New-Object System.Windows.Forms.Label
$statusLabel.Location = New-Object System.Drawing.Point(10, 15)
$statusLabel.Size = New-Object System.Drawing.Size(420, 20)
$statusLabel.Font = New-Object System.Drawing.Font($statusLabel.Font.FontFamily, 9, [System.Drawing.FontStyle]::Bold)
switch ($detectionStatus) {
  "detected" {
    $statusLabel.Text = "Paper size detected from existing project PDFs"
    $statusLabel.ForeColor = [System.Drawing.Color]::Green
  }
  "no_match" {
    $statusLabel.Text = "No matching PDFs found in project folder"
    $statusLabel.ForeColor = [System.Drawing.Color]::DarkOrange
  }
  "disabled" {
    $statusLabel.Text = "Auto-detect disabled"
    $statusLabel.ForeColor = [System.Drawing.Color]::Gray
  }
  default {
    $statusLabel.Text = "Auto-detection not available"
    $statusLabel.ForeColor = [System.Drawing.Color]::Gray
  }
}
$form.Controls.Add($statusLabel)

$label = New-Object System.Windows.Forms.Label
$label.Location = New-Object System.Drawing.Point(10, 45)
$label.Size = New-Object System.Drawing.Size(420, 20)
if ($detectedPaperSize) {
  $label.Text = "Confirm the detected size or select a different one:"
} elseif ($AutoDetectPaperSize) {
  $label.Text = "Please select a paper size for plotting:"
} else {
  $label.Text = "Please enter or select a paper size for plotting:"
}
$form.Controls.Add($label)

$comboBox = New-Object System.Windows.Forms.ComboBox
$comboBox.Location = New-Object System.Drawing.Point(10, 70)
$comboBox.Size = New-Object System.Drawing.Size(410, 20)
if ($AutoDetectPaperSize) {
  $comboBox.DropDownStyle = "DropDownList"
}
else {
  $comboBox.DropDownStyle = "DropDown"
}

# Add paper sizes with checkmark for detected size
$selectedIndex = 0
$index = 0
foreach ($size in $paperSizes) {
  if ($detectedPaperSize -and $size -eq $detectedPaperSize) {
    [void] $comboBox.Items.Add("$size  [Detected]")
    $selectedIndex = $index
  } else {
    [void] $comboBox.Items.Add($size)
  }
  $index++
}
if ($comboBox.Items.Count -gt 0) {
  $comboBox.SelectedIndex = $selectedIndex
}
$form.Controls.Add($comboBox)

$okButton = New-Object System.Windows.Forms.Button
$okButton.Location = New-Object System.Drawing.Point(255, 110)
$okButton.Size = New-Object System.Drawing.Size(75, 25)
$okButton.Text = "OK"
$okButton.DialogResult = [System.Windows.Forms.DialogResult]::OK
$form.AcceptButton = $okButton
$form.Controls.Add($okButton)

$cancelButton = New-Object System.Windows.Forms.Button
$cancelButton.Location = New-Object System.Drawing.Point(340, 110)
$cancelButton.Size = New-Object System.Drawing.Size(80, 25)
$cancelButton.Text = "Cancel"
$cancelButton.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
$form.CancelButton = $cancelButton
$form.Controls.Add($cancelButton)

$form.add_Shown({
    Show-FormWindow $form
    $form.TopMost = $true
    $form.WindowState = [System.Windows.Forms.FormWindowState]::Normal
    Move-FormToPrimaryScreen $form
    $form.Activate()
    $form.BringToFront()
    $comboBox.Focus()
  })

$form.add_Resize({
    if ($form.WindowState -eq [System.Windows.Forms.FormWindowState]::Minimized) {
      $form.WindowState = [System.Windows.Forms.FormWindowState]::Normal
      Move-FormToPrimaryScreen $form
      $form.Activate()
      $form.BringToFront()
    }
  })

Write-Host "PROGRESS: Waiting for paper size confirmation..."
Write-Host "PROGRESS: Paper size dialog should be visible on the primary display."
Write-Host "PROGRESS: TRACE branch=paper_size_dialog"
$result = $form.ShowDialog()

if ($result -ne [System.Windows.Forms.DialogResult]::OK) {
  Write-Host "PROGRESS: CANCELLED: Operation cancelled by user."; exit 2
}

# Remove the " [Detected]" suffix if present to get the actual paper size
$selectedPaperSize = ($comboBox.Text -replace '\s+\[Detected\]$', '').Trim()
if ([string]::IsNullOrWhiteSpace($selectedPaperSize)) {
  Write-Host "PROGRESS: ERROR: No paper size selected."
  exit 1
}
}

# --- BATCH PROCESSING SETUP ---
Write-Host "PROGRESS: Preparing to plot $($files.Count) file(s)..."
$basePlotDir = Join-Path -Path ([Environment]::GetFolderPath("MyDocuments")) -ChildPath "AutoCAD Plots"
$timestamp = Get-Date -Format 'yyyy-MM-dd_HH-mm-ss'
$firstDwgItem = Get-Item -LiteralPath ([string]$files[0]) -ErrorAction SilentlyContinue
$candidateParentDir = if ($firstDwgItem -and $firstDwgItem.Directory -and $firstDwgItem.Directory.Parent -and $firstDwgItem.Directory.Parent.Parent) {
  $firstDwgItem.Directory.Parent.Name
} elseif ($firstDwgItem -and $firstDwgItem.Directory -and $firstDwgItem.Directory.Parent) {
  $firstDwgItem.Directory.Name
} else {
  "Plots"
}
$firstFileParentDirName = ($candidateParentDir -replace '[<>:"/\\|?*]', '_').Trim().TrimEnd('.')
if ([string]::IsNullOrWhiteSpace($firstFileParentDirName)) {
  $firstFileParentDirName = "Plots"
}
$batchOutputDir = Join-Path -Path (Join-Path -Path $basePlotDir -ChildPath $firstFileParentDirName) -ChildPath $timestamp
if (Test-Path -LiteralPath $batchOutputDir) {
  $batchOutputDir = "${batchOutputDir}_$([guid]::NewGuid().ToString('N').Substring(0, 6))"
}
New-Item -ItemType Directory -Force -Path $batchOutputDir | Out-Null
$combinedPdfName = Resolve-CombinedPdfName -DwgPath ([string]$files[0]) -OutputDirectory $batchOutputDir -MaxFullPathLength $MaxCombinedPdfFullPathLength

# --- SINGLE LOG FILE SETUP ---
$logFile = Join-Path $batchOutputDir "_BatchPlotLog.txt"
"===== Batch Plot Started: $(Get-Date -f 'yyyy-MM-dd HH:mm:ss') =====" | Out-File -LiteralPath $logFile
"Selected Paper Size: $selectedPaperSize" | Out-File -LiteralPath $logFile -Append
"AutoCAD Core Used: $acadCore" | Out-File -LiteralPath $logFile -Append
"ARCALIGNEDTEXT module candidates: $($arcAlignedTextSupportCandidates -join '; ')" | Out-File -LiteralPath $logFile -Append
"Strip PDF Layers: $StripPdfLayers" | Out-File -LiteralPath $logFile -Append
"Refresh Excel OLE Links: $RefreshExcelOleLinks" | Out-File -LiteralPath $logFile -Append
"Plot Modelspace Extents: $PlotModelExtents" | Out-File -LiteralPath $logFile -Append
"Full AutoCAD Executable: $fullAcadExe" | Out-File -LiteralPath $logFile -Append
"Output Folder: $batchOutputDir" | Out-File -LiteralPath $logFile -Append
"Combined PDF Name: $combinedPdfName" | Out-File -LiteralPath $logFile -Append
"Processing $($files.Count) files..." | Out-File -LiteralPath $logFile -Append
Write-Host "PROGRESS: LOG_FILE: $logFile"

# Initialize lists to track progress and generated files
$allGeneratedPdfs = [System.Collections.ArrayList]::new()
$failed = @()
$oleRefreshFailures = @()
$arcAlignedTextSupportFailures = @()
$noPdfOutputFailures = @()
$pdfMergeFailed = $false
$pdfLayerCleanupFailed = $false
$pdfShrinkFailed = $false
$i = 0

# Orders one drawing's layout PDFs the way its tabs are ordered in AutoCAD.
# The plot LISP reports "ACIES_LAYOUT_ORDER:<n>:<layout>|" before plotting each
# layout ("|" cannot appear in a layout name, so it ends the name even when
# Core Console prints its next prompt on the same line). PDFs that match no
# reported layout keep name order, after the rest.
function Get-LayoutPdfPathsInTabOrder {
  param(
    [string[]]$PdfPaths,
    [string[]]$OutputLines,
    [string]$DwgNameWithoutExt,
    [string]$Marker = "ACIES_LAYOUT_ORDER:"
  )

  $positionByFileName = @{}
  $pattern = [regex]::Escape($Marker) + '(\d+):([^|]+)\|'
  foreach ($line in @($OutputLines)) {
    foreach ($match in [regex]::Matches(("$line" -replace ([char]0), ''), $pattern)) {
      $fileName = ("$DwgNameWithoutExt-$($match.Groups[2].Value).pdf").ToUpperInvariant()
      # A drawing re-plotted after an OLE refresh reports its layouts again; keep the last run.
      $positionByFileName[$fileName] = [int]$match.Groups[1].Value
    }
  }

  $unordered = [int]::MaxValue
  return @(
    @($PdfPaths) |
      Where-Object { $_ } |
      Sort-Object -Property @(
        @{ Expression = {
            $key = [IO.Path]::GetFileName($_).ToUpperInvariant()
            if ($positionByFileName.ContainsKey($key)) { $positionByFileName[$key] } else { $unordered }
          } },
        @{ Expression = { $_ } }
      )
  )
}

function Invoke-CorePlotAttempt {
  param(
    [string]$DwgPath,
    [string]$DwgNameWithoutExt,
    [string]$OutputDirectory,
    [string]$PaperSize,
    [string]$LogFile,
    [bool]$OleRefreshAlreadyAttempted,
    [bool]$RefreshOleLinks = $RefreshExcelOleLinks,
    [bool]$PlotModelExtentsMode = $PlotModelExtents,
    [switch]$PrepareOnly,
    [int]$TimeoutSeconds = 300
  )

  $attemptId = [guid]::NewGuid().ToString("N")
  $lispFile = Join-Path $env:TEMP "plot_layouts_$attemptId.lsp"
  $scriptFile = Join-Path $env:TEMP "run_plot_$attemptId.scr"
  $lispOutputDir = $OutputDirectory -replace '\\', '\\'
  $lispPaperSize = ($PaperSize -replace '\\', '\\') -replace '"', '\"'
  $oleRefreshEnabledLiteral = if ($RefreshOleLinks) { "T" } else { "nil" }
  $oleRefreshAttemptedLiteral = if ($OleRefreshAlreadyAttempted) { "T" } else { "nil" }
  $plotModelExtentsLiteral = if ($PlotModelExtentsMode) { "T" } else { "nil" }

  $lispContent = @"
(setq *acies-refresh-excel-ole-links* $oleRefreshEnabledLiteral)
(setq *acies-ole-refresh-attempted* $oleRefreshAttemptedLiteral)
(setq *acies-plot-model-extents* $plotModelExtentsLiteral)

(defun InspectLinkedOLEs (/ selection count index sourceApp)
  ;; DXF group 71 is the OLE item type (1=linked, 2=embedded, 3=static), but
  ;; Core Console cannot load OLE servers and reports 0 for every item, so a
  ;; (71 . 1) filter never matches. Count the items whose source application
  ;; (group 3) is Excel instead; the full AutoCAD pass reads group 71 correctly
  ;; and only saves the drawing when an item is really linked. ssget avoids
  ;; ActiveX, which is not dependable in Core Console.
  (setq selection (ssget "_X" '((0 . "OLE2FRAME"))))
  (setq count 0)
  (if selection
    (progn
      (setq index 0)
      (while (< index (sslength selection))
        (setq sourceApp (cdr (assoc 3 (entget (ssname selection index)))))
        (if (and sourceApp (wcmatch (strcase sourceApp) "*EXCEL*"))
          (setq count (1+ count))
        )
        (setq index (1+ index))
      )
    )
  )
  (if (> count 0)
    (princ (strcat "\n${oleCheckPresentMarker}:" (itoa count)))
    (princ "\n$oleCheckAbsentMarker")
  )
  count
)

(defun SafeInspectLinkedOLEs (/ result)
  (setq result (vl-catch-all-apply 'InspectLinkedOLEs '()))
  (if (vl-catch-all-error-p result)
    (progn
      (princ (strcat "\n${oleCheckErrorMarker}: " (vl-catch-all-error-message result)))
      -1
    )
    result
  )
)

(defun AciesLog (msg)
  (princ (strcat "\n" msg))
)

(defun AciesSafeArxLoad (module / res msg)
  (if (and module (> (strlen module) 0))
    (progn
      (setq res (vl-catch-all-apply 'arxload (list module)))
      (if (vl-catch-all-error-p res)
        (progn
          (setq msg (strcase (vl-catch-all-error-message res)))
          (or (wcmatch msg "*ALREADY*LOADED*")
              (wcmatch msg "*DUPLICATE*LOAD*"))
        )
        T
      )
    )
    nil
  )
)

(defun EnsureArcAlignedTextSupport (/ candidates candidate resolved loaded)
  (setq loaded nil)
  (setq candidates (list $lispArcAlignedTextSupportCandidates))
  (foreach candidate candidates
    (if (not loaded)
      (progn
        (setq resolved (findfile candidate))
        (if (not resolved)
          (setq resolved candidate)
        )
        (if (AciesSafeArxLoad resolved)
          (setq loaded T)
        )
      )
    )
  )
  loaded
)

(defun SafeRegenAll (/ result)
  (setq result (vl-catch-all-apply 'command (list "._REGENALL")))
  (if (vl-catch-all-error-p result)
    (AciesLog (strcat "REGENALL skipped: " (vl-catch-all-error-message result)))
  )
)

;; BACKGROUNDPLOT, DEMANDLOAD and PROXYSHOW are saved in the user's AutoCAD profile, which
;; Core Console shares. Keep their values and put them back before the session quits.
(defun AciesSavePlotSettings ()
  (if (not *acies-saved-plot-settings*)
    (setq *acies-saved-plot-settings*
      (mapcar '(lambda (name) (cons name (getvar name))) '("BACKGROUNDPLOT" "DEMANDLOAD" "PROXYSHOW"))
    )
  )
)

(defun AciesRestorePlotSettings ()
  (foreach setting *acies-saved-plot-settings*
    (vl-catch-all-apply 'setvar (list (car setting) (cdr setting)))
  )
  (setq *acies-saved-plot-settings* nil)
)

(defun EnsurePublishPreflight (/ hasArcAlignedText arcSupportLoaded arcSelectResult)
  (AciesSavePlotSettings)
  (setvar "BACKGROUNDPLOT" 0)
  (setvar "DEMANDLOAD" 3)
  (setvar "PROXYSHOW" 1)
  (setq hasArcAlignedText nil)
  (setq arcSelectResult (vl-catch-all-apply 'ssget (list "_X" (list (cons 0 "ARCALIGNEDTEXT")))))
  (if (vl-catch-all-error-p arcSelectResult)
    (progn
      (AciesLog (strcat "${preflightErrorMarker}: " (vl-catch-all-error-message arcSelectResult)))
      (AciesLog "$plotDecisionSkipMarker")
      nil
    )
    (progn
      (setq hasArcAlignedText (and arcSelectResult (> (sslength arcSelectResult) 0)))
      (if hasArcAlignedText
        (progn
          (AciesLog "$arcCheckPresentMarker")
          (AciesLog "Loading ARCALIGNEDTEXT support module (ctextapp.arx)...")
          (setq arcSupportLoaded (EnsureArcAlignedTextSupport))
          (SafeRegenAll)
          (if arcSupportLoaded
            (progn
              (AciesLog "$arcModuleLoadSuccessMarker")
              (AciesLog "$plotDecisionContinueMarker")
              T
            )
            (progn
              (AciesLog "$arcModuleLoadFailedMarker")
              (AciesLog "$arcAlignedTextFailureMarker")
              (AciesLog "$plotDecisionSkipMarker")
              nil
            )
          )
        )
        (progn
          (AciesLog "$arcCheckAbsentMarker")
          (AciesLog "$arcModuleLoadSkippedMarker")
          (AciesLog "$plotDecisionContinueMarker")
          T
        )
      )
    )
  )
)

;; The ACAD_LAYOUT dictionary is keyed by name, so walking it yields layouts
;; alphabetically. Each layout's TabOrder (DXF 71) is the order of the tabs in
;; AutoCAD, which is the order sheets must be published in.
(defun AciesLayoutsInTabOrder (/ layout-dict item layout-name layout-data tab-order layouts)
  (setq layout-dict (dictsearch (namedobjdict) "ACAD_LAYOUT"))
  (foreach item layout-dict
    (cond
      ((= (car item) 3) (setq layout-name (cdr item)))
      ((and (= (car item) 350) layout-name)
        (setq layout-data (entget (cdr item)))
        (setq tab-order (cdr (assoc 71 layout-data)))
        (if (/= (strcase layout-name) "MODEL")
          (setq layouts (cons (cons (if tab-order tab-order 32767) layout-name) layouts))
        )
        (setq layout-name nil)
      )
    )
  )
  (mapcar 'cdr (vl-sort (reverse layouts) '(lambda (a b) (< (car a) (car b)))))
)

(defun PlotLayoutsAfterPreflight (/ layout-name layout-index pdfName preflightResult *error*)
  (defun *error* (msg)
    (AciesRestorePlotSettings)
    (if msg (princ (strcat "\n; error: " msg)))
    (princ)
  )
  (setq preflightResult (vl-catch-all-apply 'EnsurePublishPreflight '()))
  (if (vl-catch-all-error-p preflightResult)
    (progn
      (AciesLog (strcat "${preflightErrorMarker}: " (vl-catch-all-error-message preflightResult)))
      (AciesLog "$plotDecisionSkipMarker")
      (AciesRestorePlotSettings)
      (command "_.QUIT")
    )
    (if preflightResult
      (progn
        (if *acies-plot-model-extents*
          (progn
            (AciesLog (strcat "${layoutOrderMarker}1:Model|"))
            (setvar "CTAB" "Model")
            (setq pdfName (strcat "$lispOutputDir\\" "$DwgNameWithoutExt" "-Model.pdf"))
            ;; Model space -PLOT prompts for Extents/Fit/Center and Shade Plot ("A")
            ;; instead of Paper space's Layout/1:1/scale/PS-first/hide-PS prompts.
            (command "-PLOT" "Y" "Model" "DWG to PDF.pc3" "$lispPaperSize" "I" "L" "N" "E" "F" "C" "Y" "510-monochrome.ctb" "Y" "A" pdfName "N" "Y")
          )
          (progn
            (setq layout-index 0)
            (foreach layout-name (AciesLayoutsInTabOrder)
              (setq layout-index (1+ layout-index))
              (AciesLog (strcat "$layoutOrderMarker" (itoa layout-index) ":" layout-name "|"))
              (setvar "CTAB" layout-name)
              (setq pdfName (strcat "$lispOutputDir\\" "$DwgNameWithoutExt" "-" layout-name ".pdf"))
              (command "-PLOT" "Y" "" "DWG to PDF.pc3" "$lispPaperSize" "I" "L" "N" "L" "1:1" "0.00,0.00" "Y" "510-monochrome.ctb" "Y" "N" "N" "N" pdfName "N" "Y")
            )
          )
        )
        (AciesRestorePlotSettings)
        (command "_.QUIT")
      )
      (progn
        (AciesLog "Skipping plot because ARCALIGNEDTEXT support is unavailable in headless mode.")
        (AciesRestorePlotSettings)
        (command "_.QUIT")
      )
    )
  )
)

(defun c:PlotAllLayouts (/ linkedOleCount)
  (setq linkedOleCount (SafeInspectLinkedOLEs))
  (cond
    ((< linkedOleCount 0)
      (AciesLog "$plotDecisionSkipMarker")
      (command "_.QUIT")
    )
    ((and *acies-refresh-excel-ole-links*
          (not *acies-ole-refresh-attempted*)
          (> linkedOleCount 0))
      (AciesLog "$oleRefreshRequiredMarker")
      (AciesLog "$plotDecisionRefreshOleMarker")
      (command "_.QUIT")
    )
    (T (PlotLayoutsAfterPreflight))
  )
  (princ)
)
"@

  try {
    Set-Content -Encoding Default -LiteralPath $lispFile -Value $lispContent
    $lispPathForScript = $lispFile -replace '\\', '/'
    # Core Console treats an opened drawing as changed, so QUIT asks "Really
    # want to discard all changes?" An answer passed inside LISP is ignored and
    # the prompt's <N> default resaves the DWG, which would make it look newer
    # than its Excel workbook. Answering Y on its own script line discards.
    # The generated LISP lives outside AutoCAD's trusted paths on a default profile.
    $scriptLines = @(Get-AcadTrustedLoadScriptLines -LoadLines @(
      "(load `"$lispPathForScript`")"
    )) + @('PlotAllLayouts', '_Y')
    Set-Content -Encoding Default -LiteralPath $scriptFile -Value $scriptLines

    if ($PrepareOnly) {
      return [pscustomobject]@{
        LispFile   = $lispFile
        ScriptFile = $scriptFile
        DwgPath    = $DwgPath
      }
    }

    Invoke-WithAcadIsolation { param($profileName, $profileDir)
      $plotOutput = @()
      $acadExitCode = -1
      $psi = New-Object System.Diagnostics.ProcessStartInfo
      $psi.FileName = $acadCore
      $psi.Arguments = "/i `"$DwgPath`" /s `"$scriptFile`" /isolate `"$profileName`" `"$profileDir`""
      $psi.WorkingDirectory = $env:TEMP
      $psi.UseShellExecute = $false
      $psi.RedirectStandardOutput = $true
      $psi.RedirectStandardError = $true
      $psi.CreateNoWindow = $true
      $proc = New-Object System.Diagnostics.Process
      $proc.StartInfo = $psi
      try {
        [void]$proc.Start()
        $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
        $stderrTask = $proc.StandardError.ReadToEndAsync()
        $timeoutMs = [Math]::Max(1000, $TimeoutSeconds * 1000)
        $exited = $proc.WaitForExit($timeoutMs)
        if (-not $exited) {
          try { $proc.Kill() } catch {}
          try { [void]$proc.WaitForExit(5000) } catch {}
          $acadExitCode = -1
          $timeoutMsg = "Timed out after ${TimeoutSeconds}s waiting for accoreconsole.exe."
          $plotOutput += $timeoutMsg
          Write-Host "PROGRESS: ERROR: $([IO.Path]::GetFileName($DwgPath)) - $timeoutMsg"
        }
        else {
          $acadExitCode = $proc.ExitCode
          $stdoutText = try { $stdoutTask.GetAwaiter().GetResult() } catch { "" }
          $stderrText = try { $stderrTask.GetAwaiter().GetResult() } catch { "" }
          foreach ($chunk in @($stdoutText, $stderrText)) {
            if (-not [string]::IsNullOrEmpty($chunk)) {
              $plotOutput += @($chunk -split "`r?`n")
            }
          }
        }
      }
      finally {
        try { $proc.Dispose() } catch {}
      }
      if ($plotOutput.Count -gt 0) {
        $plotOutput | Out-File -LiteralPath $LogFile -Append
      }
      return [pscustomobject]@{
        Output = @($plotOutput)
        ExitCode = $acadExitCode
      }
    }
  }
  finally {
    if (-not $PrepareOnly) {
      foreach ($tempPath in @($lispFile, $scriptFile)) {
        if (Test-Path -LiteralPath $tempPath -PathType Leaf) {
          Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
        }
      }
    }
  }
}

function Get-AutocadProfileSnapshot {
  $snapshot = @()
  $varNames = @("SECURELOAD", "BACKGROUNDPLOT", "DEMANDLOAD", "PROXYSHOW")
  try {
    $root = "HKCU:\Software\Autodesk\AutoCAD"
    if (-not (Test-Path -LiteralPath $root)) { return $snapshot }
    foreach ($key in @(Get-ChildItem -Path $root -Recurse -ErrorAction SilentlyContinue)) {
      if ($key.PSChildName -ine "Variables") { continue }
      $props = Get-ItemProperty -LiteralPath $key.PSPath -ErrorAction SilentlyContinue
      if ($null -eq $props) { continue }
      foreach ($v in $varNames) {
        if ($props.PSObject.Properties[$v]) {
          $snapshot += [pscustomobject]@{
            Path  = $key.PSPath
            Name  = $v
            Value = $props.$v
          }
        }
      }
    }
  }
  catch {}
  return $snapshot
}

function Restore-AutocadProfileSnapshot {
  param([object[]]$Snapshot)
  foreach ($entry in @($Snapshot)) {
    try {
      if (Test-Path -LiteralPath $entry.Path) {
        Set-ItemProperty -LiteralPath $entry.Path -Name $entry.Name -Value $entry.Value -ErrorAction SilentlyContinue
      }
    }
    catch {}
  }
}

function Resolve-FastPlotWorkerDll {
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

function Read-ProcessStreamTaskSafely {
  param(
    $Task,
    [int]$WaitMilliseconds = 2000
  )

  if ($null -eq $Task) { return "" }
  try {
    if ($Task.Wait($WaitMilliseconds)) {
      return [string]$Task.GetAwaiter().GetResult()
    }
  }
  catch {}
  return ""
}

function Invoke-FastOlePreflightBatch {
  param(
    [string[]]$DwgPaths,
    [int]$TimeoutSeconds = 120
  )

  $counts = @{}
  $list = @($DwgPaths | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) })
  if ($list.Count -eq 0) { return $counts }

  $workerDll = Resolve-FastPlotWorkerDll -AcadCorePath $acadCore
  if (-not $workerDll) { return $counts }

  $tempDir = Join-Path $env:TEMP ("acies-plot-preflight-" + [guid]::NewGuid().ToString("N"))
  New-Item -Path $tempDir -ItemType Directory -Force | Out-Null
  try {
    $stagedDll = Join-Path $tempDir "XrefsAndLayersWorker.dll"
    Copy-Item -LiteralPath $workerDll -Destination $stagedDll -Force
    $listFile = Join-Path $tempDir "preflight_files.txt"
    $outFile = Join-Path $tempDir "preflight_out.tsv"
    $scrFile = Join-Path $tempDir "preflight.scr"
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($listFile, [string[]]$list, $utf8NoBom)

    $dllEsc = $stagedDll -replace '\\', '/'
    $scrLines = @(Get-AcadTrustedLoadScriptLines -LoadLines @("(command `"_.NETLOAD`" `"$dllEsc`")")) + @(
      "ACIESXLSFASTPLOTPREFLIGHT",
      "_.QUIT", "_Y"
    )
    [System.IO.File]::WriteAllText($scrFile, ($scrLines -join "`r`n") + "`r`n", $utf8NoBom)

    $env:ACIES_XLS_PREFLIGHT_FILES = $listFile
    $env:ACIES_XLS_PREFLIGHT_OUT = $outFile
    Invoke-WithAcadIsolation { param($profileName, $profileDir)
      $psi = New-Object System.Diagnostics.ProcessStartInfo
      $psi.FileName = $acadCore
      $psi.Arguments = ('/s "{0}" /isolate "{1}" "{2}"' -f $scrFile, $profileName, $profileDir)
      $psi.WorkingDirectory = $env:TEMP
      $psi.UseShellExecute = $false
      $psi.RedirectStandardOutput = $true
      $psi.RedirectStandardError = $true
      $psi.CreateNoWindow = $true
      $proc = New-Object System.Diagnostics.Process
      $proc.StartInfo = $psi
      try {
        [void]$proc.Start()
        $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
        $stderrTask = $proc.StandardError.ReadToEndAsync()
        $timeoutMs = [Math]::Max(1000, $TimeoutSeconds * 1000)
        if (-not $proc.WaitForExit($timeoutMs)) {
          try { $proc.Kill() } catch {}
          try { [void]$proc.WaitForExit(5000) } catch {}
          Write-Host "PROGRESS: Fast OLE preflight timed out after ${TimeoutSeconds}s; falling back to per-drawing checks."
        }
        else {
          [void](Read-ProcessStreamTaskSafely -Task $stdoutTask)
          [void](Read-ProcessStreamTaskSafely -Task $stderrTask)
        }
      }
      finally {
        try { $proc.Dispose() } catch {}
      }
    }
    Remove-Item Env:\ACIES_XLS_PREFLIGHT_FILES,Env:\ACIES_XLS_PREFLIGHT_OUT -ErrorAction SilentlyContinue

    if ((Test-Path -LiteralPath "$outFile.ready" -PathType Leaf) -and (Test-Path -LiteralPath $outFile -PathType Leaf)) {
      foreach ($line in @(Get-Content -LiteralPath $outFile -Encoding UTF8)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $cols = @($line -split "`t")
        if ($cols[0] -eq "PREFLIGHT" -and $cols.Count -ge 3) {
          $n = 0
          if ([int]::TryParse($cols[2], [ref]$n)) {
            $counts[$cols[1].ToLowerInvariant()] = $n
          }
        }
      }
    }
  }
  catch {}
  finally {
    Remove-Item Env:\ACIES_XLS_PREFLIGHT_FILES,Env:\ACIES_XLS_PREFLIGHT_OUT -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
  }
  return $counts
}

function Invoke-CorePlotBatchParallel {
  param(
    [object[]]$PlotJobs,
    [int]$MaxConcurrency = 4,
    [int]$TimeoutSeconds = 300
  )

  $jobs = @($PlotJobs)
  $results = @{}
  if ($jobs.Count -eq 0) { return $results }
  if ($MaxConcurrency -lt 1) { $MaxConcurrency = 1 }

  $profileSnapshot = Get-AutocadProfileSnapshot
  $active = New-Object 'System.Collections.Generic.List[object]'
  $nextIndex = 0
  $completedCount = 0

  try {
    while ($nextIndex -lt $jobs.Count -or $active.Count -gt 0) {
      while ($nextIndex -lt $jobs.Count -and $active.Count -lt $MaxConcurrency) {
        $job = $jobs[$nextIndex]
        $nextIndex++
        $isolation = $null
        $proc = $null
        try {
          $isolation = New-AcadIsolationProfile
          $psi = New-Object System.Diagnostics.ProcessStartInfo
          $psi.FileName = $acadCore
          $psi.Arguments = ('/i "{0}" /s "{1}" /isolate {2} "{3}"' -f $job.DwgPath, $job.ScriptFile, $isolation.Name, $isolation.Folder)
          $psi.WorkingDirectory = $env:TEMP
          $psi.UseShellExecute = $false
          $psi.RedirectStandardOutput = $true
          $psi.RedirectStandardError = $true
          $psi.CreateNoWindow = $true
          $proc = [System.Diagnostics.Process]::Start($psi)
          $active.Add([pscustomobject]@{
            Job        = $job
            Proc       = $proc
            StdoutTask = $proc.StandardOutput.ReadToEndAsync()
            StderrTask = $proc.StandardError.ReadToEndAsync()
            StartedAt  = [DateTime]::UtcNow
            Isolation  = $isolation.Folder
          })
        }
        catch {
          $startErr = $_.Exception.Message
          if ($proc) {
            try { if (-not $proc.HasExited) { $proc.Kill(); [void]$proc.WaitForExit(5000) } } catch {}
            try { $proc.Dispose() } catch {}
          }
          if ($isolation -and $isolation.Folder) {
            Remove-AcadIsolationProfile -Folder $isolation.Folder
          }
          foreach ($tp in @($job.LispFile, $job.ScriptFile)) {
            if ($tp -and (Test-Path -LiteralPath $tp -PathType Leaf)) {
              Remove-Item -LiteralPath $tp -Force -ErrorAction SilentlyContinue
            }
          }
          $results[$job.Key] = [pscustomobject]@{
            Output   = @("Failed to start accoreconsole.exe: $startErr")
            ExitCode = -1
          }
          $completedCount++
          Write-Host "PROGRESS: Plotting $completedCount of $($jobs.Count): $([IO.Path]::GetFileName($job.DwgPath))"
        }
      }

      if ($active.Count -eq 0) { continue }
      Start-Sleep -Milliseconds 120
      for ($idx = $active.Count - 1; $idx -ge 0; $idx--) {
        $slot = $active[$idx]
        $elapsed = ([DateTime]::UtcNow - $slot.StartedAt).TotalSeconds
        $timedOut = $false
        if (-not $slot.Proc.HasExited) {
          if ($elapsed -ge $TimeoutSeconds) {
            $timedOut = $true
            try { $slot.Proc.Kill() } catch {}
            try { [void]$slot.Proc.WaitForExit(5000) } catch {}
          }
          else {
            continue
          }
        }
        else {
          try { [void]$slot.Proc.WaitForExit(5000) } catch {}
        }

        $stdoutText = Read-ProcessStreamTaskSafely -Task $slot.StdoutTask
        $stderrText = Read-ProcessStreamTaskSafely -Task $slot.StderrTask
        $lines = @()
        foreach ($chunk in @($stdoutText, $stderrText)) {
          if (-not [string]::IsNullOrEmpty($chunk)) {
            $lines += @($chunk -split "`r?`n")
          }
        }
        if ($timedOut) {
          $lines += "Timed out after ${TimeoutSeconds}s waiting for accoreconsole.exe."
        }
        $exitCode = if ($timedOut) { -1 } else { $slot.Proc.ExitCode }
        $results[$slot.Job.Key] = [pscustomobject]@{
          Output   = $lines
          ExitCode = $exitCode
        }
        $completedCount++
        Write-Host "PROGRESS: Plotting $completedCount of $($jobs.Count): $([IO.Path]::GetFileName($slot.Job.DwgPath))"
        foreach ($tp in @($slot.Job.LispFile, $slot.Job.ScriptFile)) {
          if ($tp -and (Test-Path -LiteralPath $tp -PathType Leaf)) {
            Remove-Item -LiteralPath $tp -Force -ErrorAction SilentlyContinue
          }
        }
        try { $slot.Proc.Dispose() } catch {}
        Remove-AcadIsolationProfile -Folder $slot.Isolation
        $active.RemoveAt($idx)
      }
    }
  }
  finally {
    foreach ($slot in @($active | ForEach-Object { $_ })) {
      try { if (-not $slot.Proc.HasExited) { $slot.Proc.Kill(); [void]$slot.Proc.WaitForExit(5000) } } catch {}
      try { $slot.Proc.Dispose() } catch {}
      Remove-AcadIsolationProfile -Folder $slot.Isolation
      foreach ($tp in @($slot.Job.LispFile, $slot.Job.ScriptFile)) {
        if ($tp -and (Test-Path -LiteralPath $tp -PathType Leaf)) {
          Remove-Item -LiteralPath $tp -Force -ErrorAction SilentlyContinue
        }
      }
    }
    Restore-AutocadProfileSnapshot -Snapshot $profileSnapshot
  }

  return $results
}

# --- Main Processing Loop (Fast OLE Preflight + Parallel Plotting for multi-DWG sets) ---
$useParallelPlotting = ($files.Count -gt 1)
$parallelResultsByKey = @{}
$parallelOutDirByKey = @{}
$precheckFailedDwgs = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
$precheckOleInfoByDwg = @{}

if ($useParallelPlotting) {
  $oleCandidateDwgs = New-Object 'System.Collections.Generic.List[string]'
  for ($fi = 0; $fi -lt $files.Count; $fi++) {
    $fp = $files[$fi]
    $refreshForDwg = $RefreshExcelOleLinks
    $freshness = $null
    $skipReason = ""
    if ($RefreshExcelOleLinks) {
      $freshness = Get-ExcelLinkFreshness -DwgPath $fp
      if ($freshness.Decision -eq "skip") {
        $refreshForDwg = $false
        $skipReason = $freshness.Reason
      }
      else {
        $oleCandidateDwgs.Add($fp)
      }
    }
    $precheckOleInfoByDwg[$fp.ToLowerInvariant()] = [pscustomobject]@{
      RefreshForDwg = $refreshForDwg
      Freshness     = $freshness
      SkipReason    = $skipReason
      Refreshed     = $false
    }
  }

  # 1) Single-session .NET preflight for OLE2FRAME presence (~2s for entire set).
  if ($oleCandidateDwgs.Count -gt 0) {
    Write-Host "PROGRESS: Fast-checking $($oleCandidateDwgs.Count) drawing(s) for linked Excel OLE objects..."
    $oleCounts = Invoke-FastOlePreflightBatch -DwgPaths @($oleCandidateDwgs | ForEach-Object { $_ })
    foreach ($fp in @($oleCandidateDwgs | ForEach-Object { $_ })) {
      $k = $fp.ToLowerInvariant()
      if (-not $oleCounts.ContainsKey($k)) { continue }
      $cnt = $oleCounts[$k]
      $info = $precheckOleInfoByDwg[$k]
      if ($cnt -eq 0) {
        $info.RefreshForDwg = $false
      }
      elseif ($cnt -gt 0) {
        $dwgNameOnly = [IO.Path]::GetFileName($fp)
        Write-Host "PROGRESS: Linked Excel OLE content detected in $dwgNameOnly."
        if ($info.Freshness) { Write-Host "PROGRESS: $dwgNameOnly - $($info.Freshness.Reason)" }
        Write-Host "PROGRESS: Refreshing linked Excel content in $dwgNameOnly and saving the drawing..."
        "OLE_REFRESH: Required for $fp" | Out-File -LiteralPath $logFile -Append
        $oleRes = Invoke-FullAutoCadOleRefresh -AcadExe $fullAcadExe -DwgPath $fp -LogFile $logFile -TimeoutSeconds 180
        "OLE_REFRESH_RESULT: $($oleRes.Status) - $($oleRes.Message)" | Out-File -LiteralPath $logFile -Append
        if ($oleRes.Status -eq "success") {
          Write-Host "PROGRESS: $dwgNameOnly - $($oleRes.Message)"
          $info.Refreshed = $true
          $info.RefreshForDwg = $false
        }
        else {
          Write-Host "PROGRESS: ERROR: $dwgNameOnly - $($oleRes.Message) Plot skipped to prevent stale OLE content."
          "Plot skipped because linked Excel OLE refresh did not complete." | Out-File -LiteralPath $logFile -Append
          if (-not ($oleRefreshFailures -contains $fp)) { $oleRefreshFailures += $fp }
          if (-not ($failed -contains $fp)) { $failed += $fp }
          [void]$precheckFailedDwgs.Add($fp)
        }
      }
    }
  }

  # 2) Prepare isolated per-DWG plot jobs and run up to 4 Core Console sessions in parallel.
  $parallelJobs = New-Object 'System.Collections.Generic.List[object]'
  for ($fi = 0; $fi -lt $files.Count; $fi++) {
    $fp = $files[$fi]
    if ($precheckFailedDwgs.Contains($fp)) { continue }
    try {
      $dwgItemTmp = Get-Item -LiteralPath $fp -ErrorAction Stop
    }
    catch {
      $missingMsg = "Could not access drawing: $($_.Exception.Message)"
      Write-Host "PROGRESS: ERROR: $([IO.Path]::GetFileName($fp)) - $missingMsg"
      "$fp - $missingMsg" | Out-File -LiteralPath $logFile -Append
      if (-not ($failed -contains $fp)) { $failed += $fp }
      [void]$precheckFailedDwgs.Add($fp)
      continue
    }
    $key = "dwg_$fi"
    $isolatedDir = Join-Path $batchOutputDir ("_dwg_$fi")
    New-Item -Path $isolatedDir -ItemType Directory -Force | Out-Null
    $parallelOutDirByKey[$key] = $isolatedDir
    $info = $precheckOleInfoByDwg[$fp.ToLowerInvariant()]
    $prep = Invoke-CorePlotAttempt `
      -DwgPath $fp `
      -DwgNameWithoutExt $dwgItemTmp.BaseName `
      -OutputDirectory $isolatedDir `
      -PaperSize $selectedPaperSize `
      -LogFile $logFile `
      -OleRefreshAlreadyAttempted ([bool]$info.Refreshed) `
      -RefreshOleLinks ([bool]$info.RefreshForDwg) `
      -PrepareOnly
    $parallelJobs.Add([pscustomobject]@{
      Key        = $key
      DwgPath    = $fp
      LispFile   = $prep.LispFile
      ScriptFile = $prep.ScriptFile
    })
  }

  if ($parallelJobs.Count -gt 0) {
    Write-Host "PROGRESS: Plotting $($parallelJobs.Count) drawing(s) in parallel (up to 4 workers)..."
    $parallelResultsByKey = Invoke-CorePlotBatchParallel -PlotJobs @($parallelJobs | ForEach-Object { $_ }) -MaxConcurrency 4
  }
}

# --- Collect Results & Handle Single-File / Fallback Runs (Preserving Exact Sheet Order) ---
foreach ($dwgPath in $files) {
  $i++
  $parallelKey = "dwg_$($i - 1)"

  if ($useParallelPlotting -and $precheckFailedDwgs.Contains($dwgPath)) {
    continue
  }

  try {
    $dwgItem = Get-Item -LiteralPath $dwgPath -ErrorAction Stop
  }
  catch {
    $missingMsg = "Could not access drawing: $($_.Exception.Message)"
    Write-Host "PROGRESS: ERROR: $([IO.Path]::GetFileName($dwgPath)) - $missingMsg"
    "$dwgPath - $missingMsg" | Out-File -LiteralPath $logFile -Append
    if (-not ($failed -contains $dwgPath)) { $failed += $dwgPath }
    continue
  }
  $dwgNameWithoutExt = $dwgItem.BaseName

  if (-not $useParallelPlotting) {
    Write-Host "PROGRESS: Plotting $i of $($files.Count): $($dwgItem.Name)"
  }

  "===== $(Get-Date -f 'yyyy-MM-dd HH:mm:ss') Start Plotting: $($dwgItem.Name) =====" | Out-File -LiteralPath $logFile -Append

  $dwgPdfSearchDir = if ($useParallelPlotting -and $parallelOutDirByKey.ContainsKey($parallelKey)) {
    $parallelOutDirByKey[$parallelKey]
  }
  else {
    $batchOutputDir
  }

  $existingPerDwgPdfs = if ($useParallelPlotting) {
    @()
  }
  else {
    @(Get-ChildItem -LiteralPath $batchOutputDir -Filter "$($dwgNameWithoutExt)-*.pdf" -ErrorAction SilentlyContinue)
  }
  $existingPerDwgPdfSet = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
  foreach ($existingPdf in $existingPerDwgPdfs) {
    [void]$existingPerDwgPdfSet.Add($existingPdf.FullName)
  }

  # Compare the discipline folder's Excel workbooks with the drawing before
  # Core Console opens it. A drawing saved after every workbook already holds
  # the current linked content, so the slow full AutoCAD refresh is skipped.
  $refreshOleLinksForDwg = $RefreshExcelOleLinks
  $excelLinkFreshness = $null
  $oleRefreshSkipReason = ""
  if ($useParallelPlotting -and $precheckOleInfoByDwg.ContainsKey($dwgPath.ToLowerInvariant())) {
    $info = $precheckOleInfoByDwg[$dwgPath.ToLowerInvariant()]
    $refreshOleLinksForDwg = [bool]$info.RefreshForDwg
    $excelLinkFreshness = $info.Freshness
    $oleRefreshSkipReason = $info.SkipReason
    if ($excelLinkFreshness) {
      "EXCEL_LINK_CHECK: $($excelLinkFreshness.Decision) - $($excelLinkFreshness.Reason)" | Out-File -LiteralPath $logFile -Append
    }
  }
  elseif ($RefreshExcelOleLinks) {
    $excelLinkFreshness = Get-ExcelLinkFreshness -DwgPath $dwgPath
    "EXCEL_LINK_CHECK: $($excelLinkFreshness.Decision) - $($excelLinkFreshness.Reason)" | Out-File -LiteralPath $logFile -Append
    if ($excelLinkFreshness.Decision -eq "skip") {
      $refreshOleLinksForDwg = $false
      $oleRefreshSkipReason = $excelLinkFreshness.Reason
    }
  }

  if ($useParallelPlotting -and $parallelResultsByKey.ContainsKey($parallelKey)) {
    $plotAttempt = $parallelResultsByKey[$parallelKey]
    if ($plotAttempt.Output.Count -gt 0) {
      $plotAttempt.Output | Out-File -LiteralPath $logFile -Append
    }
  }
  else {
    $plotAttempt = Invoke-CorePlotAttempt `
      -DwgPath $dwgPath `
      -DwgNameWithoutExt $dwgNameWithoutExt `
      -OutputDirectory $dwgPdfSearchDir `
      -PaperSize $selectedPaperSize `
      -LogFile $logFile `
      -OleRefreshAlreadyAttempted $false `
      -RefreshOleLinks $refreshOleLinksForDwg
  }
  $plotOutput = @($plotAttempt.Output)
  $code = $plotAttempt.ExitCode

  $initialPlotOutputText = ($plotOutput | ForEach-Object { "$_" }) -join [Environment]::NewLine
  $initialPlotOutputNormalized = $initialPlotOutputText -replace ([char]0), ''
  $oleRefreshRequired = $refreshOleLinksForDwg -and (
    $initialPlotOutputNormalized -match [regex]::Escape($oleRefreshRequiredMarker)
  )

  if ($oleRefreshRequired) {
    Write-Host "PROGRESS: Linked Excel OLE content detected in $($dwgItem.Name)."
    if ($excelLinkFreshness) {
      Write-Host "PROGRESS: $($dwgItem.Name) - $($excelLinkFreshness.Reason)"
    }
    Write-Host "PROGRESS: Refreshing linked Excel content in $($dwgItem.Name) and saving the drawing..."
    "OLE_REFRESH: Required for $dwgPath" | Out-File -LiteralPath $logFile -Append
    $oleRefreshResult = Invoke-FullAutoCadOleRefresh `
      -AcadExe $fullAcadExe `
      -DwgPath $dwgPath `
      -LogFile $logFile `
      -TimeoutSeconds 180

    "OLE_REFRESH_RESULT: $($oleRefreshResult.Status) - $($oleRefreshResult.Message)" | Out-File -LiteralPath $logFile -Append
    if ($oleRefreshResult.Status -eq "success") {
      Write-Host "PROGRESS: $($dwgItem.Name) - $($oleRefreshResult.Message)"
    }
    else {
      Write-Host "PROGRESS: ERROR: $($dwgItem.Name) - $($oleRefreshResult.Message) Plot skipped to prevent stale OLE content."
      "Plot skipped because linked Excel OLE refresh did not complete." | Out-File -LiteralPath $logFile -Append
      if (-not ($oleRefreshFailures -contains $dwgPath)) {
        $oleRefreshFailures += $dwgPath
      }
      if (-not ($failed -contains $dwgPath)) {
        $failed += $dwgPath
      }
      "===== $(Get-Date -f 'yyyy-MM-dd HH:mm:ss') Done: $($dwgItem.Name) =====" | Out-File -LiteralPath $logFile -Append
      continue
    }

    $plotAttempt = Invoke-CorePlotAttempt `
      -DwgPath $dwgPath `
      -DwgNameWithoutExt $dwgNameWithoutExt `
      -OutputDirectory $dwgPdfSearchDir `
      -PaperSize $selectedPaperSize `
      -LogFile $logFile `
      -OleRefreshAlreadyAttempted $true
    $plotOutput = @($plotAttempt.Output)
    $code = $plotAttempt.ExitCode
  }

  $plotOutputText = ($plotOutput | ForEach-Object { "$_" }) -join [Environment]::NewLine
  $plotOutputTextNormalized = $plotOutputText -replace ([char]0), ''
  $normalizedOutputLines = @(
    $plotOutput | ForEach-Object { ("$_" -replace ([char]0), '') }
  )
  $arcCheckPresent = $plotOutputTextNormalized -match [regex]::Escape($arcCheckPresentMarker)
  $arcCheckAbsent = $plotOutputTextNormalized -match [regex]::Escape($arcCheckAbsentMarker)
  $arcModuleLoadSuccess = $plotOutputTextNormalized -match [regex]::Escape($arcModuleLoadSuccessMarker)
  $arcModuleLoadFailed = $plotOutputTextNormalized -match [regex]::Escape($arcModuleLoadFailedMarker)
  $arcModuleLoadSkipped = $plotOutputTextNormalized -match [regex]::Escape($arcModuleLoadSkippedMarker)
  $plotDecisionContinue = $plotOutputTextNormalized -match [regex]::Escape($plotDecisionContinueMarker)
  $plotDecisionSkip = $plotOutputTextNormalized -match [regex]::Escape($plotDecisionSkipMarker)
  $oleCheckPresent = $plotOutputTextNormalized -match [regex]::Escape($oleCheckPresentMarker)
  $oleCheckAbsent = $plotOutputTextNormalized -match [regex]::Escape($oleCheckAbsentMarker)
  $oleCheckError = $plotOutputTextNormalized -match [regex]::Escape($oleCheckErrorMarker)
  $missingArcAlignedTextSupport = $plotOutputTextNormalized -match [regex]::Escape($arcAlignedTextFailureMarker)
  $preflightError = $plotOutputTextNormalized -match [regex]::Escape($preflightErrorMarker)
  $preflightErrorLine = @(
    $normalizedOutputLines |
      Where-Object { $_ -like "*$preflightErrorMarker*" } |
      Select-Object -First 1
  )

  $arcCheckStatus = "unknown"
  if ($arcCheckPresent) { $arcCheckStatus = "present" }
  elseif ($arcCheckAbsent) { $arcCheckStatus = "absent" }

  $arcModuleLoadStatus = "unknown"
  if ($arcModuleLoadSuccess) { $arcModuleLoadStatus = "success" }
  elseif ($arcModuleLoadFailed) { $arcModuleLoadStatus = "failed" }
  elseif ($arcModuleLoadSkipped) { $arcModuleLoadStatus = "skipped" }

  $plotDecision = "unknown"
  if ($plotDecisionContinue) { $plotDecision = "continue" }
  elseif ($plotDecisionSkip) { $plotDecision = "skip" }

  $oleCheckStatus = "unknown"
  if ($oleCheckPresent) { $oleCheckStatus = "present" }
  elseif ($oleCheckAbsent) { $oleCheckStatus = "absent" }
  elseif ($oleCheckError) { $oleCheckStatus = "error" }

  if ($oleCheckError) {
    Write-Host "PROGRESS: ERROR: $($dwgItem.Name) - Could not inspect linked Excel OLE objects. Plot skipped to prevent stale OLE content."
  }
  elseif ($oleCheckAbsent) {
    Write-Host "PROGRESS: No linked Excel OLE content detected in $($dwgItem.Name); continuing headless publish."
  }
  elseif ($oleCheckPresent -and $oleRefreshSkipReason) {
    Write-Host "PROGRESS: Linked Excel OLE content detected in $($dwgItem.Name); skipped the Excel refresh. $oleRefreshSkipReason"
  }
  elseif ($oleCheckPresent -and -not $RefreshExcelOleLinks) {
    Write-Host "PROGRESS: Linked Excel OLE content detected in $($dwgItem.Name), but automatic refresh is disabled."
  }

  $currentPerDwgPdfs = @(Get-ChildItem -LiteralPath $dwgPdfSearchDir -Filter "$($dwgNameWithoutExt)-*.pdf" -ErrorAction SilentlyContinue | Sort-Object FullName)
  $newPerDwgPdfs = @($currentPerDwgPdfs | Where-Object { -not $existingPerDwgPdfSet.Contains($_.FullName) })
  $newPerDwgPdfCount = $newPerDwgPdfs.Count

  "ARC_CHECK: $arcCheckStatus" | Out-File -LiteralPath $logFile -Append
  "ARC_MODULE_LOAD: $arcModuleLoadStatus" | Out-File -LiteralPath $logFile -Append
  "OLE_CHECK: $oleCheckStatus" | Out-File -LiteralPath $logFile -Append
  "PLOT_DECISION: $plotDecision" | Out-File -LiteralPath $logFile -Append
  "PDF_COUNT_AFTER_DWG: $newPerDwgPdfCount" | Out-File -LiteralPath $logFile -Append
  Write-Host "TELEMETRY: $($dwgItem.Name): OLE_CHECK=$oleCheckStatus; ARC_CHECK=$arcCheckStatus; ARC_MODULE_LOAD=$arcModuleLoadStatus; PLOT_DECISION=$plotDecision; PDF_COUNT_AFTER_DWG=$newPerDwgPdfCount"

  $preflightSkipped = ($plotDecision -eq "skip")
  $noPdfOutputFailure = (($plotDecision -eq "continue" -or $plotDecision -eq "unknown") -and $newPerDwgPdfCount -eq 0)

  if ($missingArcAlignedTextSupport -or ($preflightSkipped -and $arcCheckStatus -eq "present" -and $arcModuleLoadStatus -eq "failed")) {
    if (-not ($arcAlignedTextSupportFailures -contains $dwgPath)) {
      $arcAlignedTextSupportFailures += $dwgPath
    }
    Write-Host "PROGRESS: ERROR: $($dwgItem.Name) - ARCALIGNEDTEXT support missing (ctextapp.arx is not loadable by accoreconsole)."
    "ARCALIGNEDTEXT support failure detected in headless plotting output." | Out-File -LiteralPath $logFile -Append
    "Hint: Ensure Express Tools is installed and ctextapp.arx is loadable by accoreconsole." | Out-File -LiteralPath $logFile -Append
  }
  elseif ($preflightSkipped) {
    Write-Host "PROGRESS: ERROR: $($dwgItem.Name) - Plot skipped by preflight checks."
    "Plot skipped by preflight checks." | Out-File -LiteralPath $logFile -Append
  }
  if ($preflightError) {
    $details = if ($preflightErrorLine) { $preflightErrorLine } else { "Preflight reported an unspecified AutoLISP error." }
    Write-Host "PROGRESS: ERROR: $($dwgItem.Name) - $details"
    "Preflight error detail: $details" | Out-File -LiteralPath $logFile -Append
  }

  if ($noPdfOutputFailure) {
    if (-not ($noPdfOutputFailures -contains $dwgPath)) {
      $noPdfOutputFailures += $dwgPath
    }
    $noPdfMsg = if ($PlotModelExtents) {
      "No PDF was generated from modelspace extents."
    } else {
      "No PDFs were generated from layouts."
    }
    Write-Host "PROGRESS: ERROR: $($dwgItem.Name) - $noPdfMsg"
    "$noPdfMsg" | Out-File -LiteralPath $logFile -Append
  }

  if ($code -ne 0) {
    Write-Host "PROGRESS: ERROR: $($dwgItem.Name) - accoreconsole exited with code $code."
  }
  "ExitCode: $code" | Out-File -LiteralPath $logFile -Append

  if ($code -ne 0 -or $missingArcAlignedTextSupport -or $preflightSkipped -or $preflightError -or $noPdfOutputFailure) {
    Write-AcadOutputTail -Label $dwgItem.Name -Lines $normalizedOutputLines
    Write-Host "Plot log: $logFile"
    if (-not ($failed -contains $dwgPath)) {
      $failed += $dwgPath
    }
  }
  else {
    if ($newPerDwgPdfs.Count -gt 0) {
      $pdfPaths = @(Get-LayoutPdfPathsInTabOrder `
        -PdfPaths @($newPerDwgPdfs | ForEach-Object { $_.FullName }) `
        -OutputLines $normalizedOutputLines `
        -DwgNameWithoutExt $dwgNameWithoutExt `
        -Marker $layoutOrderMarker)
      if ($useParallelPlotting -and $dwgPdfSearchDir -ne $batchOutputDir) {
        $movedPaths = @()
        foreach ($srcPdf in $pdfPaths) {
          $pdfFileName = [IO.Path]::GetFileName($srcPdf)
          $destPdf = Join-Path $batchOutputDir $pdfFileName
          if (Test-Path -LiteralPath $destPdf) {
            $pdfStem = [IO.Path]::GetFileNameWithoutExtension($pdfFileName)
            $pdfExt = [IO.Path]::GetExtension($pdfFileName)
            $collisionIdx = 2
            while (Test-Path -LiteralPath $destPdf) {
              $destPdf = Join-Path $batchOutputDir ("{0} ({1}){2}" -f $pdfStem, $collisionIdx, $pdfExt)
              $collisionIdx++
            }
          }
          Move-Item -LiteralPath $srcPdf -Destination $destPdf
          $movedPaths += $destPdf
        }
        $pdfPaths = $movedPaths
      }
      $allGeneratedPdfs.AddRange($pdfPaths)
    }
  }
  if ($useParallelPlotting -and $dwgPdfSearchDir -ne $batchOutputDir -and (Test-Path -LiteralPath $dwgPdfSearchDir -PathType Container)) {
    Remove-Item -LiteralPath $dwgPdfSearchDir -Recurse -Force -ErrorAction SilentlyContinue
  }
  "===== $(Get-Date -f 'yyyy-MM-dd HH:mm:ss') Done: $($dwgItem.Name) =====" | Out-File -LiteralPath $logFile -Append
}

# --- FINAL MERGE (After the loop) ---
$finalCombinedPdfPath = ""
if ($allGeneratedPdfs.Count -eq 1) {
  $combinedPdfPath = [string]$allGeneratedPdfs[0]
  $finalCombinedPdfPath = $combinedPdfPath
  $singlePdfName = [IO.Path]::GetFileName($combinedPdfPath)
  Write-Host "PROGRESS: Single sheet published ($singlePdfName); skipping PDF combine."
  "Single PDF generated ($singlePdfName); skipped PDF merge." | Out-File -LiteralPath $logFile -Append
  if ($PlotModelExtents) {
    Write-Host "PROGRESS: Adding modelspace sheet label to $singlePdfName..."
    $labelOutput = & $pythonExecutable $pythonScriptPath --label-only $combinedPdfPath 2>&1
    if ($LASTEXITCODE -eq 0) {
      "Modelspace PDF labeling completed." | Out-File -LiteralPath $logFile -Append
      $labelOutput | ForEach-Object { [string]$_ } | Out-File -LiteralPath $logFile -Append
    }
    else {
      Write-Host "PROGRESS: WARNING: Could not add modelspace sheet label to $singlePdfName."
      "Modelspace PDF labeling failed:" | Out-File -LiteralPath $logFile -Append
      $labelOutput | ForEach-Object { [string]$_ } | Out-File -LiteralPath $logFile -Append
    }
  }
}
elseif ($allGeneratedPdfs.Count -gt 1) {
  Write-Host "PROGRESS: Combining $($allGeneratedPdfs.Count) generated PDFs..."
  $combinedPdfPath = Join-Path $batchOutputDir $combinedPdfName
   
  $mergeManifestPath = ""
  try {
    $pdfPathsList = @($allGeneratedPdfs | ForEach-Object { [string]$_ })
    $estimatedArgLen = $combinedPdfPath.Length + (($pdfPathsList | Measure-Object -Property Length -Sum).Sum) + ($pdfPathsList.Count * 3)
    if ($estimatedArgLen -gt 24000) {
      $mergeManifestPath = Join-Path $env:TEMP ("acies_merge_list_" + [guid]::NewGuid().ToString("N") + ".txt")
      $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
      [System.IO.File]::WriteAllLines($mergeManifestPath, [string[]]$pdfPathsList, $utf8NoBom)
      $pythonArgs = @($combinedPdfPath, "@$mergeManifestPath")
    }
    else {
      $pythonArgs = @($combinedPdfPath) + $pdfPathsList
    }
    if ($PlotModelExtents) {
      $pythonArgs = @("--label-modelspace") + $pythonArgs
    }

    $mergeOutput = & $pythonExecutable $pythonScriptPath @pythonArgs 2>&1
  }
  finally {
    if ($mergeManifestPath -and (Test-Path -LiteralPath $mergeManifestPath -PathType Leaf)) {
      Remove-Item -LiteralPath $mergeManifestPath -Force -ErrorAction SilentlyContinue
    }
  }
   
  if ($LASTEXITCODE -eq 0) {
    "Python script executed successfully." | Out-File -LiteralPath $logFile -Append
    $mergeOutput | ForEach-Object { [string]$_ } | Out-File -LiteralPath $logFile -Append
    $finalCombinedPdfPath = $combinedPdfPath
  }
  else {
    $pdfMergeFailed = $true
    $finalCombinedPdfPath = ""
    $mergeErrorSummary = Get-ToolOutputSummary -Output $mergeOutput
    Write-Host "PROGRESS: ERROR: PDF merging failed: $mergeErrorSummary"
    "PDF Merging Failed. Output from Python script:" | Out-File -LiteralPath $logFile -Append
    $mergeOutput | ForEach-Object { [string]$_ } | Out-File -LiteralPath $logFile -Append
  }
}
else {
  Write-Host "PROGRESS: No PDFs were generated to combine."
  "No PDFs were generated to merge." | Out-File -LiteralPath $logFile -Append
}

if (-not [string]::IsNullOrWhiteSpace($finalCombinedPdfPath)) {
  if ($StripPdfLayers) {
    if ($allGeneratedPdfs.Count -eq 1) {
      Write-Host "PROGRESS: Removing PDF layers from published PDF..."
    }
    else {
      Write-Host "PROGRESS: Removing PDF layers from combined PDF..."
    }
    $stripOutput = & $pythonExecutable $stripPdfLayersScriptPath $combinedPdfPath 2>&1
    if ($LASTEXITCODE -eq 0) {
      "PDF layer cleanup completed." | Out-File -LiteralPath $logFile -Append
      $stripOutput | ForEach-Object { [string]$_ } | Out-File -LiteralPath $logFile -Append
    }
    else {
      $pdfLayerCleanupFailed = $true
      $finalCombinedPdfPath = ""
      Write-Host "PROGRESS: ERROR: PDF layer cleanup failed."
      "PDF layer cleanup failed. Output from Python script:" | Out-File -LiteralPath $logFile -Append
      $stripOutput | ForEach-Object { [string]$_ } | Out-File -LiteralPath $logFile -Append
    }
  }

  $shrinkPercentInt = [int]$ShrinkPercent
  if ($shrinkPercentInt -lt 5) { $shrinkPercentInt = 5 }
  if ($shrinkPercentInt -gt 100) { $shrinkPercentInt = 100 }
  if (-not $pdfLayerCleanupFailed -and $shrinkPercentInt -lt 100) {
    if (Test-Path -LiteralPath $shrinkScriptPath -PathType Leaf) {
      $shrunkName = "_shrink_$([guid]::NewGuid().ToString('N').Substring(0, 8)).pdf"
      $shrunkPath = Join-Path $batchOutputDir $shrunkName
      if (Test-Path -LiteralPath $shrunkPath -PathType Leaf) {
        Remove-Item -LiteralPath $shrunkPath -Force
      }
      if ($allGeneratedPdfs.Count -eq 1) {
        Write-Host "PROGRESS: Shrinking published PDF to $shrinkPercentInt%..."
      }
      else {
        Write-Host "PROGRESS: Shrinking combined PDF to $shrinkPercentInt%..."
      }
      $shrinkOutput = & $pythonExecutable $shrinkScriptPath $combinedPdfPath $shrunkPath $shrinkPercentInt 2>&1
      if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $shrunkPath -PathType Leaf)) {
        Move-Item -LiteralPath $shrunkPath -Destination $combinedPdfPath -Force
        if ($allGeneratedPdfs.Count -eq 1) {
          "Shrunk PDF applied to final output: $([IO.Path]::GetFileName($combinedPdfPath))" | Out-File -LiteralPath $logFile -Append
        }
        else {
          "Shrunk PDF applied to final output: $combinedPdfName" | Out-File -LiteralPath $logFile -Append
        }
        $shrinkOutput | ForEach-Object { [string]$_ } | Out-File -LiteralPath $logFile -Append
        $shrinkSummaryLine = $shrinkOutput | ForEach-Object { [string]$_ } | Where-Object { $_ -match '^Optimized PDF:' } | Select-Object -First 1
        if ($shrinkSummaryLine) {
          $shrinkSummary = ($shrinkSummaryLine -replace ';.*$', ')').Trim()
          if ($shrinkSummaryLine -notmatch ';') { $shrinkSummary = $shrinkSummaryLine.Trim() }
          Write-Host "PROGRESS: $shrinkSummary"
        }
        $finalCombinedPdfPath = $combinedPdfPath
      } else {
        $pdfShrinkFailed = $true
        $finalCombinedPdfPath = ""
        if (Test-Path -LiteralPath $shrunkPath -PathType Leaf) {
          Remove-Item -LiteralPath $shrunkPath -Force -ErrorAction SilentlyContinue
        }
        Write-Host "PROGRESS: ERROR: PDF shrinking failed."
        "PDF shrinking failed. Output from Python script:" | Out-File -LiteralPath $logFile -Append
        $shrinkOutput | ForEach-Object { [string]$_ } | Out-File -LiteralPath $logFile -Append
      }
    } else {
      $pdfShrinkFailed = $true
      $finalCombinedPdfPath = ""
      Write-Host "PROGRESS: ERROR: 'shrink_pdf.py' not found."
      "'shrink_pdf.py' not found; skipped shrinking." | Out-File -LiteralPath $logFile -Append
    }
  }
}

# --- CLEANUP & NOTIFICATION ---
"===== Batch Plot Finished: $(Get-Date -f 'yyyy-MM-dd HH:mm:ss') =====" | Out-File -LiteralPath $logFile -Append
if ($arcAlignedTextSupportFailures.Count) {
  $arcFails = @($arcAlignedTextSupportFailures | Select-Object -Unique)
  $arcFailMsg = "ARCALIGNEDTEXT entities could not be plotted in headless mode because ctextapp.arx could not be loaded: $($arcFails -join ', ')"
  Write-Host "PROGRESS: ERROR: $arcFailMsg"
  Write-Host "PROGRESS: ERROR: Install/repair AutoCAD Express Tools (ctextapp.arx) for the selected AutoCAD Core Console."
  $arcFailMsg | Out-File -LiteralPath $logFile -Append
  "Install/repair AutoCAD Express Tools and verify ctextapp.arx can be loaded by accoreconsole." | Out-File -LiteralPath $logFile -Append
}
if ($oleRefreshFailures.Count) {
  $oleFails = @($oleRefreshFailures | Select-Object -Unique)
  $oleFailMsg = "Linked Excel OLE refresh did not complete; stale drawings were not plotted: $($oleFails -join ', ')"
  Write-Host "PROGRESS: ERROR: $oleFailMsg"
  $oleFailMsg | Out-File -LiteralPath $logFile -Append
}
if ($noPdfOutputFailures.Count) {
  $noPdfFails = @($noPdfOutputFailures | Select-Object -Unique)
  $noPdfFailMsg = "One or more files reported plot success but produced zero layout PDFs: $($noPdfFails -join ', ')"
  Write-Host "PROGRESS: ERROR: $noPdfFailMsg"
  $noPdfFailMsg | Out-File -LiteralPath $logFile -Append
}
if ($failed.Count) {
  $failedUnique = @($failed | Select-Object -Unique)
  $failMsg = "One or more files failed to plot: $($failedUnique -join ', ')"
  Write-Host "PROGRESS: ERROR: $failMsg"
  $failMsg | Out-File -LiteralPath $logFile -Append
}
if ($pdfLayerCleanupFailed) {
  Write-Host "PROGRESS: ERROR: Publish failed because PDF layer cleanup did not complete."
  "Publish failed because PDF layer cleanup did not complete." | Out-File -LiteralPath $logFile -Append
}
if ($pdfMergeFailed) {
  Write-Host "PROGRESS: ERROR: Publish failed because PDF merge did not complete."
  "Publish failed because PDF merge did not complete." | Out-File -LiteralPath $logFile -Append
}

if (-not [string]::IsNullOrWhiteSpace($finalCombinedPdfPath) -and (Test-Path -LiteralPath $finalCombinedPdfPath -PathType Leaf)) {
  if ($allGeneratedPdfs.Count -eq 1) {
    Write-Host "PROGRESS: SINGLE_SHEET_PDF: 1"
  }
  Write-Host "PROGRESS: COMBINED_PDF: $finalCombinedPdfPath"
}
Write-Host "PROGRESS: OUTPUT_FOLDER: $batchOutputDir"

if ($failed.Count -or $pdfLayerCleanupFailed -or $pdfMergeFailed) {
  exit 1
}
if ($pdfShrinkFailed) {
  exit 1
}
