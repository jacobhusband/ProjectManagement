param(
  [string]$AcadCore,
  [string]$ScanAllLayers = "true",
  [string]$FilesListPath = "",
  [string]$DefaultDirectory = "",
  [string]$FreezePatterns = "",
  [string]$ThawPatterns = "",
  [string]$DeletePatterns = "",
  [string]$InitialTab = ""
)

$ErrorActionPreference = "Stop"
$ProcessTimeoutSeconds = 180

# Surface otherwise-unhandled PowerShell failures through the same progress
# channel the desktop app displays in its Activity panel.
trap {
  $message = $_.Exception.Message
  if ([string]::IsNullOrWhiteSpace($message)) { $message = $_.ToString() }
  $lineNumber = $_.InvocationInfo.ScriptLineNumber
  if ($lineNumber) { $message += " (script line $lineNumber)" }
  Write-Host "PROGRESS: ERROR: Modify XREFs & Layers failed: $message"
  if (-not [string]::IsNullOrWhiteSpace($_.ScriptStackTrace)) {
    Write-Host "PROGRESS: TRACE stack=$($_.ScriptStackTrace -replace '[\r\n]+', ' <- ')"
  }
  exit 1
}

function ConvertTo-PatternArray {
  param([string]$Value)
  if ([string]::IsNullOrWhiteSpace($Value)) { return @() }
  return @(
    $Value -split ';' |
      ForEach-Object { $_.Trim() } |
      Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
  )
}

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

function Test-IsProtectedDeleteLayer {
  param([string]$LayerName)
  if ([string]::IsNullOrWhiteSpace($LayerName)) { return $true }
  $trimmed = $LayerName.Trim()
  if ($trimmed -ieq "0" -or $trimmed -ieq "Defpoints") { return $true }
  if ($trimmed.Contains('|')) { return $true }
  return $false
}

function Get-ParentDirectory {
  param([string]$Path)

  if ([string]::IsNullOrWhiteSpace($Path)) { return "" }
  try { return [IO.Path]::GetDirectoryName($Path) }
  catch { return "" }
}

function Resolve-DialogInitialDirectory {
  param(
    [string]$CandidatePath,
    [string]$FallbackPath = ""
  )

  if ([string]::IsNullOrWhiteSpace($CandidatePath)) { return $FallbackPath }
  $resolvedPath = $CandidatePath.Trim()
  if (Test-Path -LiteralPath $resolvedPath -PathType Leaf) {
    $resolvedPath = Get-ParentDirectory -Path $resolvedPath
  }
  if (-not [string]::IsNullOrWhiteSpace($resolvedPath) -and (Test-Path -LiteralPath $resolvedPath -PathType Container)) {
    return $resolvedPath
  }
  return $FallbackPath
}

# The project's Xrefs folder: the nearest "Xrefs" folder beside the host
# drawing's folder or one of its parents (<Project>\Electrical -> <Project>\Xrefs).
function Find-ProjectXrefsFolder {
  param([string]$HostDwg)

  $folder = Get-ParentDirectory -Path $HostDwg
  while (-not [string]::IsNullOrWhiteSpace($folder)) {
    $candidate = Join-Path $folder "Xrefs"
    if (Test-Path -LiteralPath $candidate -PathType Container) { return $candidate }
    $parent = Get-ParentDirectory -Path $folder
    if ($parent -eq $folder) { break }
    $folder = $parent
  }
  return ""
}

function Test-XrefSavedPathFound {
  param(
    [string]$SourceDwg,
    [string]$SavedPath,
    [bool]$AutoCadResolved
  )

  if ($AutoCadResolved) { return $true }
  if ([string]::IsNullOrWhiteSpace($SavedPath)) { return $false }
  try {
    $expandedPath = [Environment]::ExpandEnvironmentVariables($SavedPath.Trim())
    if ([IO.Path]::IsPathRooted($expandedPath)) {
      return Test-Path -LiteralPath $expandedPath -PathType Leaf
    }
    $hostFolder = Get-ParentDirectory -Path $SourceDwg
    return Test-Path -LiteralPath (Join-Path $hostFolder $expandedPath) -PathType Leaf
  }
  catch {
    return $false
  }
}

# The DWG an XREF's saved path points at, or "" when it is not on disk. AutoCAD
# also finds a moved XREF sitting beside the host drawing, so that is checked too.
function Resolve-XrefFilePath {
  param(
    [string]$SourceDwg,
    [string]$SavedPath
  )

  if ([string]::IsNullOrWhiteSpace($SavedPath)) { return "" }
  try {
    $expandedPath = [Environment]::ExpandEnvironmentVariables($SavedPath.Trim())
    $hostFolder = Get-ParentDirectory -Path $SourceDwg
    $candidates = @()
    if ([IO.Path]::IsPathRooted($expandedPath)) { $candidates += $expandedPath }
    elseif ($hostFolder) { $candidates += (Join-Path $hostFolder $expandedPath) }
    $leafName = [IO.Path]::GetFileName($expandedPath)
    if ($leafName -and $hostFolder) { $candidates += (Join-Path $hostFolder $leafName) }
    foreach ($candidate in $candidates) {
      if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        return [IO.Path]::GetFullPath($candidate)
      }
    }
  }
  catch {}
  return ""
}

# The full path a saved XREF path names, read from the host drawing's folder
# when it is relative. "" when it cannot be worked out (for example %VAR%).
function Resolve-XrefFullPath {
  param(
    [string]$SourceDwg,
    [string]$SavedPath
  )

  if ([string]::IsNullOrWhiteSpace($SavedPath)) { return "" }
  try {
    $path = $SavedPath.Trim()
    if ([IO.Path]::IsPathRooted($path)) { return [IO.Path]::GetFullPath($path) }
    if ($path.Contains('%')) { return "" }
    $hostFolder = Get-ParentDirectory -Path $SourceDwg
    if (-not $hostFolder) { return "" }
    return [IO.Path]::GetFullPath((Join-Path $hostFolder $path))
  }
  catch {
    return ""
  }
}

# The saved path to store for $TargetPath: relative to the host drawing's
# folder (.\A01-00.dwg, ..\Xrefs\A01-00.dwg), so the XREF still loads when the
# project folder is copied or moved. A path on another drive or share, or one
# that is already relative, is returned unchanged.
function ConvertTo-XrefRelativePath {
  param(
    [string]$SourceDwg,
    [string]$TargetPath
  )

  if ([string]::IsNullOrWhiteSpace($TargetPath)) { return "" }
  try {
    if (-not [IO.Path]::IsPathRooted($TargetPath)) { return $TargetPath }
    $hostFolder = Get-ParentDirectory -Path ([IO.Path]::GetFullPath($SourceDwg))
    if (-not $hostFolder) { return $TargetPath }
    $fullTarget = [IO.Path]::GetFullPath($TargetPath)
    $hostRoot = [IO.Path]::GetPathRoot($hostFolder).TrimEnd('\')
    $targetRoot = [IO.Path]::GetPathRoot($fullTarget).TrimEnd('\')
    if (-not $hostRoot -or $hostRoot -ine $targetRoot) { return $TargetPath }

    $splitOptions = [StringSplitOptions]::RemoveEmptyEntries
    $hostParts = @($hostFolder.Substring($hostRoot.Length).Split([char[]]@('\'), $splitOptions))
    $targetParts = @($fullTarget.Substring($targetRoot.Length).Split([char[]]@('\'), $splitOptions))
    if ($targetParts.Count -eq 0) { return $TargetPath }

    $common = 0
    while ($common -lt $hostParts.Count -and $common -lt ($targetParts.Count - 1) -and
      $hostParts[$common] -ieq $targetParts[$common]) {
      $common++
    }
    $segments = New-Object 'System.Collections.Generic.List[string]'
    if ($common -eq $hostParts.Count) { $segments.Add('.') }
    for ($index = $common; $index -lt $hostParts.Count; $index++) { $segments.Add('..') }
    for ($index = $common; $index -lt $targetParts.Count; $index++) { $segments.Add($targetParts[$index]) }
    return ($segments -join '\')
  }
  catch {
    return $TargetPath
  }
}

function Get-XrefIdentityKey {
  param([object]$Occurrence)

  $leafName = ""
  try { $leafName = [IO.Path]::GetFileName([string]$Occurrence.SavedPath) } catch {}
  if ([string]::IsNullOrWhiteSpace($leafName)) {
    $nameParts = @(([string]$Occurrence.Name) -split '\|')
    $leafName = [string]$nameParts[-1]
  }
  if ([string]::IsNullOrWhiteSpace($leafName)) {
    $leafName = [string]$Occurrence.Name
  }
  return $leafName.Trim().ToLowerInvariant()
}

function Join-ShortList {
  param(
    [string[]]$Values,
    [int]$MaxItems = 4
  )

  $items = @($Values | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
  if ($items.Count -eq 0) { return "" }
  if ($items.Count -le $MaxItems) { return ($items -join ", ") }
  return ("{0}, +{1} more" -f (($items | Select-Object -First $MaxItems) -join ", "), ($items.Count - $MaxItems))
}

function Get-UnifiedUpdateReportRows {
  param([Parameter(Mandatory = $true)][string]$ReportPath)

  if ([string]::IsNullOrWhiteSpace($ReportPath) -or -not (Test-Path -LiteralPath $ReportPath -PathType Leaf)) {
    return @()
  }

  $rows = New-Object 'System.Collections.Generic.List[object]'
  foreach ($line in @(Get-Content -LiteralPath $ReportPath -Encoding Default)) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $parts = @($line -split "`t", 6)
    while ($parts.Count -lt 6) { $parts += "" }
    $rows.Add([pscustomobject]@{
        OpType = $parts[0]
        Name   = $parts[1]
        Exists = $parts[2]
        Action = $parts[3]
        Result = $parts[4]
        Detail = $parts[5]
      })
  }
  return @($rows | ForEach-Object { $_ })
}

function Test-UnifiedUpdateAttempt {
  param(
    [object[]]$Rows,
    [object[]]$ExpectedXrefUpdates = @(),
    [string[]]$FreezeLayers = @(),
    [string[]]$ThawLayers = @(),
    [string[]]$DeleteLayers = @()
  )

  $rows = @($Rows)
  $expectedXrefs = @($ExpectedXrefUpdates)
  $freezeLayers = @($FreezeLayers | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
  $thawLayers = @($ThawLayers | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
  $deleteLayers = @($DeleteLayers | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })

  if ($rows.Count -eq 0) {
    return @{ Success = $false; Reason = "No update report rows were written." }
  }

  $saveRows = @($rows | Where-Object { $_.OpType -eq "SAVE" -and $_.Name -eq "<DWG_SAVE>" })
  if ($saveRows.Count -eq 0) {
    return @{ Success = $false; Reason = "No save confirmation row was written." }
  }
  $saveStatus = [string]$saveRows[-1].Result
  if ($saveStatus -ne "SAVE_OK") {
    $reason = if ([string]::IsNullOrWhiteSpace($saveStatus)) { "Save status was blank." } else { "Save status was $saveStatus." }
    return @{ Success = $false; Reason = $reason }
  }

  $missing = New-Object 'System.Collections.Generic.List[string]'
  $mismatched = New-Object 'System.Collections.Generic.List[string]'

  foreach ($expected in $expectedXrefs) {
    $matches = @($rows | Where-Object {
        $_.OpType -eq "XREF" -and $_.Name -ieq [string]$expected.Name
      })
    if ($matches.Count -eq 0) {
      $missing.Add("XREF:$($expected.Name)")
      continue
    }
    $row = $matches[-1]
    if ($row.Result -notin @("UPDATED", "ALREADY_SET") -or $row.Detail -ine [string]$expected.NewPath) {
      $mismatched.Add("XREF:$($expected.Name)->$($row.Result)")
    }
  }

  foreach ($layerName in $deleteLayers) {
    $matches = @($rows | Where-Object { $_.OpType -eq "DELETE" -and $_.Name -ieq $layerName })
    if ($matches.Count -eq 0) {
      $missing.Add("DELETE:$layerName")
      continue
    }
    $row = $matches[-1]
    if ($row.Exists -eq "T" -and -not $row.Action.StartsWith("SKIP_PROTECTED") -and $row.Result -ne "T") {
      $mismatched.Add("DELETE:$layerName->$($row.Action)")
    }
  }

  foreach ($layerName in $freezeLayers) {
    $matches = @($rows | Where-Object { $_.OpType -eq "FREEZE" -and $_.Name -ieq $layerName })
    if ($matches.Count -eq 0) {
      $missing.Add("FREEZE:$layerName")
      continue
    }
    $row = $matches[-1]
    if ($row.Exists -eq "T" -and $row.Action -ne "CONFLICT_DELETE_WINS" -and $row.Result -ne "T") {
      $mismatched.Add("FREEZE:$layerName->$($row.Result)")
    }
  }

  foreach ($layerName in $thawLayers) {
    $matches = @($rows | Where-Object { $_.OpType -eq "THAW" -and $_.Name -ieq $layerName })
    if ($matches.Count -eq 0) {
      $missing.Add("THAW:$layerName")
      continue
    }
    $row = $matches[-1]
    if ($row.Exists -eq "T" -and $row.Action -notin @("CONFLICT_DELETE_WINS", "CONFLICT_FREEZE_WINS") -and $row.Result -ne "F") {
      $mismatched.Add("THAW:$layerName->$($row.Result)")
    }
  }

  if ($missing.Count -gt 0) {
    return @{
      Success = $false
      Reason  = ("Missing report rows for {0}." -f (Join-ShortList -Values @($missing | ForEach-Object { $_ })))
    }
  }

  if ($mismatched.Count -gt 0) {
    return @{
      Success = $false
      Reason  = ("Updates did not verify for {0}." -f (Join-ShortList -Values @($mismatched | ForEach-Object { $_ })))
    }
  }

  return @{ Success = $true; Reason = "Verified."; SaveStatus = $saveStatus }
}

$ScanAllLayers = Convert-ToBool $ScanAllLayers $true
$freezePatternList = ConvertTo-PatternArray $FreezePatterns
$thawPatternList = ConvertTo-PatternArray $ThawPatterns
$deletePatternList = ConvertTo-PatternArray $DeletePatterns

Write-Host "PROGRESS: Initializing Modify XREFs & Layers..."

. (Join-Path $PSScriptRoot 'AutoCadDiscovery.ps1')
if ($AcadCore -and (Test-Path -LiteralPath $AcadCore -PathType Leaf)) {
  $acadCore = $AcadCore
}
else {
  $acadCore = $null
  $acadInstalls = @(Find-AcadCoreConsole)
  if ($acadInstalls.Count) {
    $acadCore = $acadInstalls[0].Path
    Write-Host "PROGRESS: Found AutoCAD $($acadInstalls[0].Year) Core Console."
  }
}

if (-not $acadCore) {
  Write-Host "PROGRESS: ERROR: AutoCAD Core Console was not found."
  exit 1
}

# WinForms dialogs must run in an STA process.
if ([System.Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') {
  $ps = (Get-Process -Id $PID).Path
  $argsList = @("-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", $PSCommandPath)
  if ($AcadCore) { $argsList += @("-AcadCore", $AcadCore) }
  if ($PSBoundParameters.ContainsKey('ScanAllLayers')) { $argsList += @("-ScanAllLayers", $ScanAllLayers) }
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
  if ($PSBoundParameters.ContainsKey('InitialTab') -and -not [string]::IsNullOrWhiteSpace($InitialTab)) {
    $argsList += @("-InitialTab", $InitialTab)
  }
  $child = Start-Process -FilePath $ps -ArgumentList $argsList -Wait -PassThru
  exit $child.ExitCode
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

function Show-FormWindow {
  param([System.Windows.Forms.Form]$TargetForm)

  if ($null -eq $TargetForm) { return }
  if (-not ('AciesUi.NativeWindow' -as [type])) {
    Add-Type -Namespace AciesUi -Name NativeWindow -MemberDefinition '[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);'
  }
  [void][AciesUi.NativeWindow]::ShowWindow($TargetForm.Handle, 5)  # SW_SHOW
}

function Set-TextBoxCueBanner {
  param([System.Windows.Forms.TextBox]$TextBox, [string]$Text)

  if ($null -eq $TextBox) { return }
  try {
    if (-not ('AciesUi.CueBanner' -as [type])) {
      Add-Type -Namespace AciesUi -Name CueBanner -MemberDefinition '[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, string lParam);'
    }
    [void][AciesUi.CueBanner]::SendMessage($TextBox.Handle, 0x1501, [IntPtr]1, $Text)  # EM_SETCUEBANNER
  }
  catch {
    # Placeholder text is cosmetic; ignore failures.
  }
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
  if ($env:ACIES_NONINTERACTIVE -eq '1') {
    Write-Host "PROGRESS: Skipped the file picker because ACIES_NONINTERACTIVE is set."
    return @()
  }
  $promptForm = New-Object System.Windows.Forms.Form
  $promptForm.Text = "Select DWG files for Modify XREFs & Layers"
  $promptForm.StartPosition = "CenterScreen"
  $promptForm.Size = New-Object System.Drawing.Size(580, 190)
  $promptForm.MinimumSize = $promptForm.Size
  $promptForm.MaximumSize = $promptForm.Size
  $promptForm.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedDialog
  $promptForm.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::Font
  $promptForm.MaximizeBox = $false
  $promptForm.MinimizeBox = $false
  $promptForm.TopMost = $true
  $promptForm.ShowInTaskbar = $true

  $label = New-Object System.Windows.Forms.Label
  $label.Text = "Choose one or more discipline DWGs. Their XREFs and layers will be scanned before any drawing is changed."
  $label.Location = New-Object System.Drawing.Point(16, 16)
  $label.Size = New-Object System.Drawing.Size(540, 52)
  $promptForm.Controls.Add($label)

  $selectButton = New-Object System.Windows.Forms.Button
  $selectButton.Text = "Select DWG Files..."
  $selectButton.Size = New-Object System.Drawing.Size(210, 44)
  $selectButton.Location = New-Object System.Drawing.Point(242, 92)
  $selectButton.Font = New-Object System.Drawing.Font("Segoe UI", 9.5, [System.Drawing.FontStyle]::Bold)
  $promptForm.Controls.Add($selectButton)

  $exitButton = New-Object System.Windows.Forms.Button
  $exitButton.Text = "Exit"
  $exitButton.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
  $exitButton.Size = New-Object System.Drawing.Size(100, 44)
  $exitButton.Location = New-Object System.Drawing.Point(458, 92)
  $promptForm.Controls.Add($exitButton)

  $dialog = New-Object System.Windows.Forms.OpenFileDialog
  $dialog.Title = "Select discipline DWG files"
  $dialog.Filter = "DWG files (*.dwg)|*.dwg"
  $dialog.Multiselect = $true
  $dialog.CheckFileExists = $true
  $dialog.CheckPathExists = $true
  $dialog.RestoreDirectory = $true
  $dialog.InitialDirectory = Resolve-DialogInitialDirectory -CandidatePath $DefaultDirectory

  $selectButton.add_Click({
      $result = $dialog.ShowDialog($promptForm)
      if ($result -eq [System.Windows.Forms.DialogResult]::OK -and $dialog.FileNames.Count -gt 0) {
        $promptForm.Tag = [string[]]$dialog.FileNames
        $promptForm.DialogResult = [System.Windows.Forms.DialogResult]::OK
        $promptForm.Close()
      }
      else {
        $promptForm.Activate()
        $promptForm.BringToFront()
      }
    })
  $promptForm.add_Shown({
      Show-FormWindow $promptForm
      $selectButton.PerformClick()
    })
  $promptForm.AcceptButton = $selectButton
  $promptForm.CancelButton = $exitButton

  if ($promptForm.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
    return @($promptForm.Tag)
  }
  return @()
}

$files = @()
$filesListWasProvided = $PSBoundParameters.ContainsKey('FilesListPath')
Write-Host "PROGRESS: TRACE files_list_param_bound=$([int]$filesListWasProvided) path=$FilesListPath"
if ($filesListWasProvided -and -not [string]::IsNullOrWhiteSpace($FilesListPath)) {
  Write-Host "PROGRESS: Received selected files list: $FilesListPath"
  if (Test-Path -LiteralPath $FilesListPath -PathType Leaf) {
    $files = @(
      Get-Content -LiteralPath $FilesListPath -Encoding UTF8 |
        ForEach-Object { $_.ToString().Trim() } |
        Where-Object {
          $_ -and
          (Test-Path -LiteralPath $_ -PathType Leaf) -and
          ([IO.Path]::GetExtension($_) -ieq ".dwg")
        } |
        ForEach-Object { [IO.Path]::GetFullPath($_) } |
        Select-Object -Unique
    )
  }
}

if ($files.Count -gt 0) {
  Write-Host "PROGRESS: TRACE branch=auto_selected_files count=$($files.Count)"
  Write-Host "PROGRESS: Using $($files.Count) selected DWG file(s)."
}
else {
  Write-Host "PROGRESS: TRACE branch=manual_picker"
  Write-Host "PROGRESS: Waiting for user input..."
  $files = @(Show-DwgFileSelectionPrompt)
  if ($files.Count -eq 0) {
    Write-Host "PROGRESS: CANCELLED: No files selected."
    exit 2
  }
}

$inputFolder = Get-ParentDirectory -Path ([string]$files[0])
if ($inputFolder) {
  Write-Host "PROGRESS: INPUT_FOLDER: $inputFolder"
}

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
    $process = Start-Process -FilePath $acadCore `
      -ArgumentList "/i `"$DwgPath`" /s `"$ScriptPath`" /isolate $profileName `"$profileDir`"" `
      -PassThru -NoNewWindow `
      -RedirectStandardOutput $OutLog `
      -RedirectStandardError $ErrLog

    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
      Stop-ProcessTree -ProcessId $process.Id
      return @{ TimedOut = $true; ExitCode = $null }
    }
    $null = $process.WaitForExit()
    try { $process.Refresh() } catch {}
    $exitCode = $null
    try { if ($process.HasExited) { $exitCode = $process.ExitCode } } catch {}
    return @{ TimedOut = $false; ExitCode = $exitCode }
  }
}

function Resolve-XrefsAndLayersWorkerDll {
  param(
    [string]$AcadCorePath,
    [string]$ScriptsDir = $PSScriptRoot
  )

  $tfm = "net8.0-windows"
  try {
    if ($AcadCorePath -and (Test-Path -LiteralPath $AcadCorePath -PathType Leaf)) {
      $ver = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($AcadCorePath)
      if ($ver -and $ver.FileMajorPart -gt 0) {
        $tfm = if ($ver.FileMajorPart -ge 25) { "net8.0-windows" } else { "net48" }
      }
      elseif ($AcadCorePath -match 'AutoCAD\s+(20\d{2})') {
        $tfm = if ([int]$Matches[1] -ge 2025) { "net8.0-windows" } else { "net48" }
      }
    }
    elseif ($AcadCorePath -match 'AutoCAD\s+(20\d{2})') {
      $tfm = if ([int]$Matches[1] -ge 2025) { "net8.0-windows" } else { "net48" }
    }
  }
  catch {
    if ($AcadCorePath -match 'AutoCAD\s+(20\d{2})') {
      $tfm = if ([int]$Matches[1] -ge 2025) { "net8.0-windows" } else { "net48" }
    }
  }

  $baseDir = if (-not [string]::IsNullOrWhiteSpace($ScriptsDir)) { $ScriptsDir } else { $PSScriptRoot }
  $candidate = Join-Path $baseDir ("XrefsAndLayersWorker-bin\$tfm\XrefsAndLayersWorker.dll")
  if (Test-Path -LiteralPath $candidate -PathType Leaf) {
    return $candidate
  }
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
    $process = Start-Process -FilePath $acadCore `
      -ArgumentList "/s `"$ScriptPath`" /isolate $profileName `"$profileDir`"" `
      -PassThru -NoNewWindow `
      -RedirectStandardOutput $OutLog `
      -RedirectStandardError $ErrLog

    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
      Stop-ProcessTree -ProcessId $process.Id
      return @{ TimedOut = $true; ExitCode = $null }
    }
    $null = $process.WaitForExit()
    try { $process.Refresh() } catch {}
    $exitCode = $null
    try { if ($process.HasExited) { $exitCode = $process.ExitCode } } catch {}
    return @{ TimedOut = $false; ExitCode = $exitCode }
  }
}

$toolBase = Join-Path $env:LOCALAPPDATA "AcadHeadlessTools"
if (-not (Test-Path -LiteralPath $toolBase -PathType Container)) {
  New-Item -Path $toolBase -ItemType Directory -Force | Out-Null
}
$tempRoot = Join-Path $toolBase ("XrefsAndLayers-" + [guid]::NewGuid().ToString("N"))
New-Item -Path $tempRoot -ItemType Directory -Force | Out-Null

$workerDllSource = Resolve-XrefsAndLayersWorkerDll -AcadCorePath $acadCore
$stagedWorkerDll = ""
if ($workerDllSource) {
  $stagedWorkerDll = Join-Path $tempRoot "XrefsAndLayersWorker.dll"
  Copy-Item -LiteralPath $workerDllSource -Destination $stagedWorkerDll -Force
}

try {
  # ---------------- 1) UNIFIED SCAN (FAST .NET SINGLE-SESSION + LISP FALLBACK) ----------------
  $occurrences = New-Object 'System.Collections.Generic.List[object]'
  $scanFailures = New-Object 'System.Collections.Generic.List[string]'
  $allLayers = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)

  $drawings = @{}
  $scanQueue = New-Object 'System.Collections.Generic.Queue[object]'
  $selectedOrder = 0
  foreach ($file in $files) {
    $drawingKey = ([string]$file).ToLowerInvariant()
    if ($drawings.ContainsKey($drawingKey)) { continue }
    $selectedOrder++
    $drawings[$drawingKey] = [pscustomobject]@{
      Key           = $drawingKey
      Path          = [string]$file
      IsSelected    = $true
      SelectedIndex = $selectedOrder
      ReferencedBy  = ""
      Children      = New-Object 'System.Collections.Generic.List[string]'
    }
    $scanQueue.Enqueue($drawings[$drawingKey])
  }

  $usedFastScan = $false
  $fastScanFallbackPaths = New-Object 'System.Collections.Generic.List[string]'
  if ($stagedWorkerDll -and (Test-Path -LiteralPath $stagedWorkerDll -PathType Leaf)) {
    Write-Host "PROGRESS: Fast-scanning $($files.Count) drawing(s) for XREFs and layers..."
    $fastScanListPath = Join-Path $tempRoot "fast_scan_list.txt"
    $fastScanOutPath = Join-Path $tempRoot "fast_scan_out.tsv"
    $fastScanScrPath = Join-Path $tempRoot "fast_scan.scr"
    $fastScanOutLog = Join-Path $tempRoot "fast_scan.out.txt"
    $fastScanErrLog = Join-Path $tempRoot "fast_scan.err.txt"
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($fastScanListPath, [string[]]$files, $utf8NoBom)

    $dllForAcad = $stagedWorkerDll -replace '\\', '/'
    $fastScanScript = @(Get-AcadTrustedLoadScriptLines -LoadLines @("(command `"_.NETLOAD`" `"$dllForAcad`")")) + @(
      "ACIESXLSFASTSCAN",
      "_.QUIT", "_Y"
    )
    Set-Content -LiteralPath $fastScanScrPath -Value ($fastScanScript -join "`r`n") -Encoding ASCII

    $env:ACIES_XLS_SCAN_LIST = $fastScanListPath
    $env:ACIES_XLS_SCAN_OUT = $fastScanOutPath
    $env:ACIES_XLS_SCAN_ALL_LAYERS = if ($ScanAllLayers) { "1" } else { "0" }
    $fastScanTimeout = [Math]::Max($ProcessTimeoutSeconds, 60 + 15 * $files.Count)
    $fastResult = Invoke-AcadCoreBatch -ScriptPath $fastScanScrPath -OutLog $fastScanOutLog -ErrLog $fastScanErrLog -TimeoutSeconds $fastScanTimeout
    Remove-Item Env:\ACIES_XLS_SCAN_LIST -ErrorAction SilentlyContinue
    Remove-Item Env:\ACIES_XLS_SCAN_OUT -ErrorAction SilentlyContinue
    Remove-Item Env:\ACIES_XLS_SCAN_ALL_LAYERS -ErrorAction SilentlyContinue

    if (-not $fastResult.TimedOut -and (Test-Path -LiteralPath "$fastScanOutPath.ready" -PathType Leaf) -and (Test-Path -LiteralPath $fastScanOutPath -PathType Leaf)) {
      $usedFastScan = $true
      $scanQueue.Clear()
      foreach ($rawLine in @(Get-Content -LiteralPath $fastScanOutPath -Encoding UTF8)) {
        if ([string]::IsNullOrWhiteSpace($rawLine)) { continue }
        $cols = @($rawLine -split "`t")
        $tag = $cols[0]
        if ($tag -eq "DWG" -and $cols.Count -ge 4) {
          $dwgPath = $cols[1]
          $dwgKey = $dwgPath.ToLowerInvariant()
          if (-not $drawings.ContainsKey($dwgKey)) {
            $drawings[$dwgKey] = [pscustomobject]@{
              Key           = $dwgKey
              Path          = $dwgPath
              IsSelected    = ($cols[2] -eq "1")
              SelectedIndex = 0
              ReferencedBy  = $cols[3]
              Children      = New-Object 'System.Collections.Generic.List[string]'
            }
          }
        }
        elseif ($tag -eq "LAYER" -and $cols.Count -ge 2) {
          if (-not [string]::IsNullOrWhiteSpace($cols[1])) {
            [void]$allLayers.Add($cols[1].Trim())
          }
        }
        elseif ($tag -eq "FAIL" -and $cols.Count -ge 2) {
          $fastScanFallbackPaths.Add($cols[1])
        }
        elseif ($tag -eq "XREF" -and $cols.Count -ge 9) {
          $dwgPath = $cols[1]
          $dwgKey = $dwgPath.ToLowerInvariant()
          if (-not $drawings.ContainsKey($dwgKey)) { continue }
          $drawingObj = $drawings[$dwgKey]
          $dependent = $cols[4] -eq "1"
          $resolved = $cols[5] -eq "1"
          $overlay = $cols[6] -eq "1"
          $databaseAvailable = $cols[7] -eq "1"
          $hasHostReference = $cols[8] -eq "1"
          $found = Test-XrefSavedPathFound -SourceDwg $dwgPath -SavedPath $cols[3] -AutoCadResolved ($resolved -or $databaseAvailable)
          $status = if ($dependent) {
            if ($databaseAvailable) { "Found" } else { "Orphaned" }
          }
          elseif ($found) { "Found" }
          else { "Not Found" }

          $occurrence = [pscustomobject]@{
            SourceDwg         = $dwgPath
            DrawingKey        = $dwgKey
            Name              = $cols[2]
            SavedPath         = $cols[3]
            Status            = $status
            IsDependent       = $dependent
            IsResolved        = $resolved
            DatabaseAvailable = $databaseAvailable
            IsOverlay         = $overlay
            HasHostReference  = $hasHostReference
            Editable          = (-not $dependent)
            ReadOnlyReason    = ""
            IdentityKey       = ""
            NewPath           = ""
          }
          $occurrence.IdentityKey = Get-XrefIdentityKey -Occurrence $occurrence
          $occurrences.Add($occurrence)

          if (-not $dependent -and $hasHostReference) {
            $targetPath = Resolve-XrefFilePath -SourceDwg $dwgPath -SavedPath $cols[3]
            if ($targetPath -and [IO.Path]::GetExtension($targetPath) -ieq ".dwg") {
              $targetKey = $targetPath.ToLowerInvariant()
              if (-not $drawingObj.Children.Contains($targetKey)) { $drawingObj.Children.Add($targetKey) }
            }
          }
        }
      }

      foreach ($failedPath in @($fastScanFallbackPaths | ForEach-Object { $_ })) {
        $failedKey = $failedPath.ToLowerInvariant()
        if ($drawings.ContainsKey($failedKey)) {
          $scanQueue.Enqueue($drawings[$failedKey])
        }
      }
      Write-Host "PROGRESS: Fast scan complete ($($drawings.Count) drawing(s), $($occurrences.Count) XREF(s), $($allLayers.Count) layer(s))."
    }
    else {
      Write-Host "PROGRESS: Fast scan unavailable; falling back to per-drawing scan..."
    }
  }

  if (-not $usedFastScan -or $scanQueue.Count -gt 0) {
  $scanLspPath = Join-Path $tempRoot "scan_unified.lsp"
  $scanScrPath = Join-Path $tempRoot "scan_unified.scr"
  $scanLspForAcad = $scanLspPath -replace '\\', '/'

  $scanLisp = @'
(vl-load-com)

(defun _acies-safe-field (value / text)
  (setq text (if value value ""))
  (vl-string-translate (strcat (chr 9) (chr 10) (chr 13)) "   " text)
)

(defun _acies-parent-xref-available (name / separator parentName parentRecord parentFlags)
  (setq separator (vl-string-search "|" name))
  (if (null separator)
    "0"
    (progn
      (setq parentName (substr name 1 separator))
      (setq parentRecord (tblsearch "BLOCK" parentName))
      (setq parentFlags (if parentRecord (cdr (assoc 70 parentRecord)) 0))
      (if (and parentRecord (/= 0 (logand parentFlags 32))) "1" "0")
    )
  )
)

; AutoCAD does not flag a nested XREF: its definition looks like a directly
; attached one. The difference is that the host drawing holds no block
; reference to it; the only references sit inside the parent XREF.
(defun _acies-has-host-reference (name / blockEntity recordEntity record item found)
  (setq blockEntity (tblobjname "BLOCK" name))
  (if blockEntity
    (progn
      (setq recordEntity (cdr (assoc 330 (entget blockEntity))))
      (setq record (if recordEntity (entget recordEntity)))
      (foreach item record
        (if (and (not found) (= 331 (car item)) (entget (cdr item)))
          (setq found T)
        )
      )
    )
  )
  (if found "1" "0")
)

(defun c:ACIESUNIFIEDSCAN (/ xrefOut layerOut output block flags name rawName savedPath dependent resolved overlay databaseAvailable hostReference tab lay layName)
  (setq xrefOut (getenv "ACIES_XREF_SCAN_OUT"))
  (setq layerOut (getenv "ACIES_LAYER_SCAN_OUT"))
  (if xrefOut
    (progn
      (setq output (open xrefOut "w"))
      (if output
        (progn
          (setq tab (chr 9))
          (setq block (tblnext "BLOCK" T))
          (while block
            (setq flags (cdr (assoc 70 block)))
            (if (null flags) (setq flags 0))
            (if (/= 0 (logand flags 12))
              (progn
                (setq rawName (cdr (assoc 2 block)))
                (setq name (_acies-safe-field rawName))
                (setq hostReference (_acies-has-host-reference rawName))
                (setq savedPath (_acies-safe-field (cdr (assoc 1 block))))
                (setq dependent (if (/= 0 (logand flags 16)) "1" "0"))
                (setq resolved (if (/= 0 (logand flags 32)) "1" "0"))
                (setq overlay (if (/= 0 (logand flags 8)) "1" "0"))
                (setq databaseAvailable (_acies-parent-xref-available name))
                (write-line
                  (strcat name tab savedPath tab dependent tab resolved tab overlay tab databaseAvailable tab hostReference)
                  output
                )
              )
            )
            (setq block (tblnext "BLOCK"))
          )
          (close output)
        )
      )
    )
  )
  (if (and layerOut (> (strlen layerOut) 0))
    (progn
      (setq output (open layerOut "w"))
      (if output
        (progn
          (setq lay (tblnext "LAYER" T))
          (while lay
            (setq layName (cdr (assoc 2 lay)))
            (if (and layName (> (strlen layName) 0))
              (write-line layName output)
            )
            (setq lay (tblnext "LAYER"))
          )
          (close output)
        )
      )
    )
  )
  (princ)
)
(princ)
'@
  Set-Content -LiteralPath $scanLspPath -Value $scanLisp -Encoding Default
  # Core Console shows no dialogs, so profile-backed FILEDIA/CMDDIA/PROXYNOTICE are left alone.
  $scanScript = @(Get-AcadTrustedLoadScriptLines -LoadLines @("(load `"$scanLspForAcad`")")) + @(
    "ACIESUNIFIEDSCAN",
    "_.QUIT", "_Y"
  )
  Set-Content -LiteralPath $scanScrPath -Value ($scanScript -join "`r`n") -Encoding Default

  $scanIndex = 0
  while ($scanQueue.Count -gt 0) {
    $drawing = $scanQueue.Dequeue()
    $scanIndex++
    $dwgPath = [string]$drawing.Path
    $scanLabel = [IO.Path]::GetFileName($dwgPath)
    if (-not $drawing.IsSelected) { $scanLabel += " (referenced by $($drawing.ReferencedBy))" }
    Write-Host "PROGRESS: Scanning $scanIndex of $($scanIndex + $scanQueue.Count): $scanLabel"

    $xrefScanOutput = Join-Path $tempRoot ("xref-scan-" + [guid]::NewGuid().ToString("N") + ".tsv")
    $shouldScanLayers = $drawing.IsSelected -and ($ScanAllLayers -or $drawing.SelectedIndex -eq 1)
    $layerScanOutput = if ($shouldScanLayers) {
      Join-Path $tempRoot ("layer-scan-" + [guid]::NewGuid().ToString("N") + ".txt")
    }
    else { "" }

    $outLog = Join-Path $tempRoot "scan.out.txt"
    $errLog = Join-Path $tempRoot "scan.err.txt"
    $env:ACIES_XREF_SCAN_OUT = $xrefScanOutput
    if ($shouldScanLayers) {
      $env:ACIES_LAYER_SCAN_OUT = $layerScanOutput
    }
    else {
      Remove-Item Env:\ACIES_LAYER_SCAN_OUT -ErrorAction SilentlyContinue
    }
    $result = Invoke-AcadCore -DwgPath $dwgPath -ScriptPath $scanScrPath -OutLog $outLog -ErrLog $errLog -TimeoutSeconds $ProcessTimeoutSeconds
    Remove-Item Env:\ACIES_XREF_SCAN_OUT -ErrorAction SilentlyContinue
    Remove-Item Env:\ACIES_LAYER_SCAN_OUT -ErrorAction SilentlyContinue

    if ($result.TimedOut -or -not (Test-Path -LiteralPath $xrefScanOutput -PathType Leaf)) {
      Write-AcadOutputTail -Label ([IO.Path]::GetFileName($dwgPath)) -Paths @($outLog, $errLog)
      $scanFailures.Add([IO.Path]::GetFileName($dwgPath))
      continue
    }

    if ($shouldScanLayers -and (Test-Path -LiteralPath $layerScanOutput -PathType Leaf)) {
      foreach ($layerLine in @(Get-Content -LiteralPath $layerScanOutput -Encoding Default)) {
        if (-not [string]::IsNullOrWhiteSpace($layerLine)) {
          [void]$allLayers.Add($layerLine.Trim())
        }
      }
    }

    foreach ($line in @(Get-Content -LiteralPath $xrefScanOutput -Encoding Default)) {
      if ([string]::IsNullOrWhiteSpace($line)) { continue }
      $parts = @($line -split "`t", 7)
      while ($parts.Count -lt 7) { $parts += "" }
      $dependent = $parts[2] -eq "1"
      $resolved = $parts[3] -eq "1"
      $databaseAvailable = $parts[5] -eq "1"
      $hasHostReference = $parts[6] -eq "1"
      $found = Test-XrefSavedPathFound -SourceDwg $dwgPath -SavedPath $parts[1] -AutoCadResolved ($resolved -or $databaseAvailable)
      $status = if ($dependent) {
        if ($databaseAvailable) { "Found" } else { "Orphaned" }
      }
      elseif ($found) {
        "Found"
      }
      else {
        "Not Found"
      }
      $occurrence = [pscustomobject]@{
        SourceDwg         = $dwgPath
        DrawingKey        = [string]$drawing.Key
        Name              = $parts[0]
        SavedPath         = $parts[1]
        Status            = $status
        IsDependent       = $dependent
        IsResolved        = $resolved
        DatabaseAvailable = $databaseAvailable
        IsOverlay         = ($parts[4] -eq "1")
        HasHostReference  = $hasHostReference
        Editable          = (-not $dependent)
        ReadOnlyReason    = ""
        IdentityKey       = ""
        NewPath           = ""
      }
      $occurrence.IdentityKey = Get-XrefIdentityKey -Occurrence $occurrence
      $occurrences.Add($occurrence)

      if ($dependent -or -not $hasHostReference) { continue }
      $targetPath = Resolve-XrefFilePath -SourceDwg $dwgPath -SavedPath $parts[1]
      if (-not $targetPath -or [IO.Path]::GetExtension($targetPath) -ine ".dwg") { continue }
      $targetKey = $targetPath.ToLowerInvariant()
      if (-not $drawing.Children.Contains($targetKey)) { $drawing.Children.Add($targetKey) }
      if (-not $drawings.ContainsKey($targetKey)) {
        $drawings[$targetKey] = [pscustomobject]@{
          Key           = $targetKey
          Path          = $targetPath
          IsSelected    = $false
          SelectedIndex = 0
          ReferencedBy  = [IO.Path]::GetFileName($dwgPath)
          Children      = New-Object 'System.Collections.Generic.List[string]'
        }
        $scanQueue.Enqueue($drawings[$targetKey])
      }
    }
  }
  }

  if ($allLayers.Count -eq 0 -and $occurrences.Count -eq 0) {
    $message = if ($scanFailures.Count -gt 0) {
      "Could not scan XREFs or layers from $($scanFailures.Count) drawing(s)."
    }
    else {
      "No XREFs or layers were found in the selected drawings."
    }
    Write-Host "PROGRESS: ERROR: $message"
    exit 1
  }

  # ---------------- 2) PREPARE XREF ROWS & LAYER BUCKETS ----------------
  $placedNamesByDrawing = @{}
  foreach ($occurrence in $occurrences) {
    if (-not $occurrence.HasHostReference) { continue }
    if (-not $placedNamesByDrawing.ContainsKey($occurrence.DrawingKey)) {
      $placedNamesByDrawing[$occurrence.DrawingKey] = @{}
    }
    $placedNamesByDrawing[$occurrence.DrawingKey][([string]$occurrence.Name).ToLowerInvariant()] = $true
  }
  $referencedKeysByDrawing = @{}
  foreach ($drawingKey in @($drawings.Keys)) {
    $reached = @{}
    $pending = New-Object 'System.Collections.Generic.Queue[string]'
    foreach ($childKey in $drawings[$drawingKey].Children) { $pending.Enqueue($childKey) }
    while ($pending.Count -gt 0) {
      $nextKey = $pending.Dequeue()
      if ($nextKey -eq $drawingKey -or $reached.ContainsKey($nextKey)) { continue }
      $reached[$nextKey] = $true
      if ($drawings.ContainsKey($nextKey)) {
        foreach ($childKey in $drawings[$nextKey].Children) { $pending.Enqueue($childKey) }
      }
    }
    $referencedKeysByDrawing[$drawingKey] = $reached
  }

  $xrefRows = New-Object 'System.Collections.Generic.List[object]'
  foreach ($occurrence in $occurrences) {
    if ($occurrence.IsDependent) {
      $occurrence.ReadOnlyReason = "Nested - repair it in its parent DWG"
    }
    elseif (-not $occurrence.HasHostReference) {
      $nameKey = ([string]$occurrence.Name).ToLowerInvariant()
      $listedUnderParent = $false
      foreach ($referencedKey in $referencedKeysByDrawing[$occurrence.DrawingKey].Keys) {
        if ($placedNamesByDrawing.ContainsKey($referencedKey) -and $placedNamesByDrawing[$referencedKey].ContainsKey($nameKey)) {
          $listedUnderParent = $true
          break
        }
      }
      if ($listedUnderParent) { continue }
      $occurrence.Editable = $false
      $occurrence.ReadOnlyReason = "Not placed in this DWG - repair its parent XREF first"
    }
    $xrefRows.Add($occurrence)
  }

  $notFoundKeys = @{}
  foreach ($occurrence in $xrefRows) {
    if ($occurrence.Status -ne "Found") { $notFoundKeys[$occurrence.IdentityKey] = $true }
  }
  $sortedRows = @(
    $xrefRows |
      Sort-Object @{ Expression = { if ($notFoundKeys.ContainsKey($_.IdentityKey)) { 0 } else { 1 } } },
        IdentityKey,
        @{ Expression = { if ($drawings[$_.DrawingKey].IsSelected) { 0 } else { 1 } } },
        SourceDwg
  )
  $listedDrawingCount = @($sortedRows | ForEach-Object { $_.DrawingKey } | Sort-Object -Unique).Count
  $referencedDrawingCount = @($drawings.Values | Where-Object { -not $_.IsSelected }).Count
  $notFoundRowCount = @($sortedRows | Where-Object { $_.Status -ne "Found" }).Count

  $allSortedLayers = @($allLayers | Sort-Object)
  $layersToFreezeSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
  $layersToThawSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
  $layersToDeleteSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)

  # Pre-populate buckets when default patterns are configured (Delete > Freeze > Thaw).
  $hasDefaultPatterns = ($deletePatternList.Count -gt 0 -or $freezePatternList.Count -gt 0 -or $thawPatternList.Count -gt 0)
  if ($hasDefaultPatterns) {
    foreach ($layer in $allSortedLayers) {
      $matched = $false
      if (-not (Test-IsProtectedDeleteLayer $layer)) {
        foreach ($pat in $deletePatternList) {
          if ($layer -like $pat) {
            [void]$layersToDeleteSet.Add($layer)
            $matched = $true
            break
          }
        }
      }
      if ($matched) { continue }
      foreach ($pat in $freezePatternList) {
        if ($layer -like $pat) {
          [void]$layersToFreezeSet.Add($layer)
          $matched = $true
          break
        }
      }
      if ($matched) { continue }
      foreach ($pat in $thawPatternList) {
        if ($layer -like $pat) {
          [void]$layersToThawSet.Add($layer)
          break
        }
      }
    }
  }

  # ---------------- 3) TABBED REVIEW DIALOG ----------------
  if ($env:ACIES_NONINTERACTIVE -eq '1') {
    Write-Host "PROGRESS: Skipped review dialog because ACIES_NONINTERACTIVE is set."
    exit 0
  }

  # ---- Theme ----
  $uiFont = New-Object System.Drawing.Font("Segoe UI", 9)
  $uiFontBold = New-Object System.Drawing.Font("Segoe UI", 9, [System.Drawing.FontStyle]::Bold)
  $uiFontSemibold = New-Object System.Drawing.Font("Segoe UI Semibold", 9.5)
  $mutedColor = [System.Drawing.Color]::FromArgb(96, 96, 96)
  $dangerColor = [System.Drawing.Color]::FromArgb(168, 20, 36)
  $borderColor = [System.Drawing.Color]::FromArgb(218, 218, 218)
  $accentColor = [System.Drawing.Color]::FromArgb(0, 95, 184)
  $accentDisabledColor = [System.Drawing.Color]::FromArgb(196, 204, 214)
  $themeAvailable = @{ HeaderBack = [System.Drawing.Color]::FromArgb(238, 238, 238); HeaderFore = [System.Drawing.Color]::FromArgb(40, 40, 40); ListBack = [System.Drawing.Color]::White }
  $themeFreeze = @{ HeaderBack = [System.Drawing.Color]::FromArgb(222, 235, 252); HeaderFore = [System.Drawing.Color]::FromArgb(14, 64, 132); ListBack = [System.Drawing.Color]::White }
  $themeThaw = @{ HeaderBack = [System.Drawing.Color]::FromArgb(222, 243, 228); HeaderFore = [System.Drawing.Color]::FromArgb(22, 96, 46); ListBack = [System.Drawing.Color]::White }
  $themeDelete = @{ HeaderBack = [System.Drawing.Color]::FromArgb(252, 226, 226); HeaderFore = $dangerColor; ListBack = [System.Drawing.Color]::FromArgb(255, 248, 248) }
  $chevronRight = [string][char]0x203A
  $chevronRightDouble = [string][char]0x00BB
  $chevronLeft = [string][char]0x2039
  $chevronLeftDouble = [string][char]0x00AB

  $toolTips = New-Object System.Windows.Forms.ToolTip
  $toolTips.AutoPopDelay = 12000
  $toolTips.InitialDelay = 400

  function New-FlowRow {
    $flow = New-Object System.Windows.Forms.FlowLayoutPanel
    $flow.Dock = [System.Windows.Forms.DockStyle]::Fill
    $flow.AutoSize = $true
    $flow.AutoSizeMode = [System.Windows.Forms.AutoSizeMode]::GrowAndShrink
    $flow.WrapContents = $true
    $flow.Margin = New-Object System.Windows.Forms.Padding(0, 0, 0, 8)
    $flow.Padding = New-Object System.Windows.Forms.Padding(0)
    return $flow
  }

  function New-InlineLabel {
    param([string]$Text)
    $label = New-Object System.Windows.Forms.Label
    $label.Text = $Text
    $label.AutoSize = $true
    $label.Margin = New-Object System.Windows.Forms.Padding(0, 7, 6, 0)
    return $label
  }

  function New-TextLabel {
    param([string]$Text, [System.Drawing.Font]$Font, [System.Drawing.Color]$Color)
    $label = New-Object System.Windows.Forms.Label
    $label.Text = $Text
    $label.AutoSize = $true
    $label.Margin = New-Object System.Windows.Forms.Padding(0, 0, 0, 6)
    if ($Font) { $label.Font = $Font }
    if (-not $Color.IsEmpty) { $label.ForeColor = $Color }
    return $label
  }

  function New-ToolbarButton {
    param([string]$Text, [int]$Width = 0)
    $button = New-Object System.Windows.Forms.Button
    $button.Text = $Text
    $button.Height = 28
    $button.Margin = New-Object System.Windows.Forms.Padding(0, 2, 8, 2)
    if ($Width -gt 0) { $button.Width = $Width } else { $button.AutoSize = $true; $button.Padding = New-Object System.Windows.Forms.Padding(8, 0, 8, 0) }
    return $button
  }

  $form = New-Object System.Windows.Forms.Form
  $form.Text = "Modify XREFs & Layers"
  $form.Font = $uiFont
  $form.Size = New-Object System.Drawing.Size(1280, 820)
  $form.MinimumSize = New-Object System.Drawing.Size(960, 620)
  $form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::Font
  $form.BackColor = [System.Drawing.Color]::FromArgb(248, 248, 248)
  $form.TopMost = $true
  $form.ShowInTaskbar = $true
  $form.MaximizeBox = $true
  $form.MinimizeBox = $true
  $form.KeyPreview = $true

  # --- FOOTER (docked bottom) ---
  $footer = New-Object System.Windows.Forms.TableLayoutPanel
  $footer.Dock = [System.Windows.Forms.DockStyle]::Bottom
  $footer.Height = 62
  $footer.Padding = New-Object System.Windows.Forms.Padding(14, 10, 14, 12)
  $footer.BackColor = [System.Drawing.Color]::White
  $footer.ColumnCount = 3
  $footer.RowCount = 1
  [void]$footer.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle([System.Windows.Forms.SizeType]::Percent, 100)))
  [void]$footer.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle([System.Windows.Forms.SizeType]::AutoSize)))
  [void]$footer.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle([System.Windows.Forms.SizeType]::AutoSize)))
  [void]$footer.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::Percent, 100)))

  $pendingSummaryLabel = New-Object System.Windows.Forms.Label
  $pendingSummaryLabel.Dock = [System.Windows.Forms.DockStyle]::Fill
  $pendingSummaryLabel.TextAlign = [System.Drawing.ContentAlignment]::MiddleLeft
  $pendingSummaryLabel.AutoEllipsis = $true
  $pendingSummaryLabel.Font = $uiFontSemibold
  $footer.Controls.Add($pendingSummaryLabel, 0, 0)

  $applyButton = New-Object System.Windows.Forms.Button
  $applyButton.Text = "Apply Changes"
  $applyButton.Size = New-Object System.Drawing.Size(190, 38)
  $applyButton.Margin = New-Object System.Windows.Forms.Padding(12, 0, 8, 0)
  $applyButton.Font = $uiFontBold
  $applyButton.FlatStyle = [System.Windows.Forms.FlatStyle]::Flat
  $applyButton.FlatAppearance.BorderSize = 0
  $applyButton.BackColor = $accentDisabledColor
  $applyButton.ForeColor = [System.Drawing.Color]::White
  $applyButton.Enabled = $false
  $footer.Controls.Add($applyButton, 1, 0)

  $cancelButton = New-Object System.Windows.Forms.Button
  $cancelButton.Text = "Cancel"
  $cancelButton.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
  $cancelButton.Size = New-Object System.Drawing.Size(110, 38)
  $cancelButton.Margin = New-Object System.Windows.Forms.Padding(0)
  $footer.Controls.Add($cancelButton, 2, 0)
  $form.CancelButton = $cancelButton

  $footerRule = New-Object System.Windows.Forms.Label
  $footerRule.Dock = [System.Windows.Forms.DockStyle]::Bottom
  $footerRule.Height = 1
  $footerRule.BackColor = $borderColor

  $tabsHost = New-Object System.Windows.Forms.Panel
  $tabsHost.Dock = [System.Windows.Forms.DockStyle]::Fill
  $tabsHost.Padding = New-Object System.Windows.Forms.Padding(12, 10, 12, 10)

  $tabs = New-Object System.Windows.Forms.TabControl
  $tabs.Dock = [System.Windows.Forms.DockStyle]::Fill
  $tabs.Padding = New-Object System.Drawing.Point(14, 5)
  $tabsHost.Controls.Add($tabs)

  $form.Controls.Add($footer)
  $form.Controls.Add($footerRule)
  $form.Controls.Add($tabsHost)
  $tabsHost.BringToFront()

  # --- TAB 1: XREF PATHS ---
  $tabXrefs = New-Object System.Windows.Forms.TabPage
  $tabXrefs.Text = if ($notFoundRowCount -gt 0) {
    "XREF Paths ($($sortedRows.Count), $notFoundRowCount missing)"
  }
  else {
    "XREF Paths ($($sortedRows.Count))"
  }
  $tabXrefs.Padding = New-Object System.Windows.Forms.Padding(12)
  $tabXrefs.BackColor = [System.Drawing.Color]::White
  $tabs.TabPages.Add($tabXrefs)

  $xrefLayout = New-Object System.Windows.Forms.TableLayoutPanel
  $xrefLayout.Dock = [System.Windows.Forms.DockStyle]::Fill
  $xrefLayout.ColumnCount = 1
  $xrefLayout.RowCount = 5
  [void]$xrefLayout.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle([System.Windows.Forms.SizeType]::Percent, 100)))
  [void]$xrefLayout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::AutoSize)))
  [void]$xrefLayout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::AutoSize)))
  [void]$xrefLayout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::AutoSize)))
  [void]$xrefLayout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::Percent, 100)))
  [void]$xrefLayout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::AutoSize)))
  $tabXrefs.Controls.Add($xrefLayout)

  if ($sortedRows.Count -eq 0) {
    $xrefSummaryText = "No XREF definitions were found in the $($files.Count) selected drawing(s)."
  }
  else {
    $xrefSummaryText = "$($sortedRows.Count) XREF(s) in $listedDrawingCount drawing(s)  " + [char]0x00B7 + "  $notFoundRowCount not found"
    if ($referencedDrawingCount -gt 0) {
      $xrefSummaryText += "  " + [char]0x00B7 + "  scanned $($files.Count) selected + $referencedDrawingCount referenced drawing(s)"
    }
  }
  if ($scanFailures.Count -gt 0) {
    $xrefSummaryText += "  " + [char]0x00B7 + "  $($scanFailures.Count) drawing(s) could not be scanned"
  }
  $xrefSummaryColor = if ($scanFailures.Count -gt 0 -or $notFoundRowCount -gt 0) { $dangerColor } else { [System.Drawing.SystemColors]::ControlText }
  $xrefSummary = New-TextLabel $xrefSummaryText $uiFontSemibold $xrefSummaryColor
  $xrefLayout.Controls.Add($xrefSummary, 0, 0)

  $xrefIntro = New-TextLabel "Each row is one XREF saved in one drawing (nested XREFs appear under their parent DWG). Click Choose... or type into New Saved Path to repath it." $null $mutedColor
  $xrefIntro.Margin = New-Object System.Windows.Forms.Padding(0, 0, 0, 10)
  $xrefLayout.Controls.Add($xrefIntro, 0, 1)

  $xrefToolbar = New-FlowRow
  $xrefToolbar.Controls.Add((New-InlineLabel "Filter:"))
  $filterBox = New-Object System.Windows.Forms.TextBox
  $filterBox.Width = 280
  $filterBox.Margin = New-Object System.Windows.Forms.Padding(0, 4, 18, 0)
  $xrefToolbar.Controls.Add($filterBox)

  $notFoundCheck = New-Object System.Windows.Forms.CheckBox
  $notFoundCheck.Text = "Only show XREFs that are not found"
  $notFoundCheck.AutoSize = $true
  $notFoundCheck.Margin = New-Object System.Windows.Forms.Padding(0, 6, 18, 0)
  $xrefToolbar.Controls.Add($notFoundCheck)

  $sameXrefCheck = New-Object System.Windows.Forms.CheckBox
  $sameXrefCheck.Text = "Apply a new path to the same XREF in every drawing"
  $sameXrefCheck.Checked = $true
  $sameXrefCheck.AutoSize = $true
  $sameXrefCheck.Margin = New-Object System.Windows.Forms.Padding(0, 6, 0, 0)
  $xrefToolbar.Controls.Add($sameXrefCheck)
  $xrefLayout.Controls.Add($xrefToolbar, 0, 2)
  $toolTips.SetToolTip($filterBox, "Matches XREF name, drawing, current path, or new path.")
  $toolTips.SetToolTip($sameXrefCheck, "When on, choosing or typing a path for one row also fills every other editable row for the same XREF.")

  $grid = New-Object System.Windows.Forms.DataGridView
  $grid.Dock = [System.Windows.Forms.DockStyle]::Fill
  $gridFrame = New-Object System.Windows.Forms.Panel
  $gridFrame.Dock = [System.Windows.Forms.DockStyle]::Fill
  $gridFrame.Margin = New-Object System.Windows.Forms.Padding(0, 0, 0, 10)
  $gridFrame.Padding = New-Object System.Windows.Forms.Padding(1)
  $gridFrame.BackColor = $borderColor
  $gridFrame.Controls.Add($grid)
  $grid.AllowUserToAddRows = $false
  $grid.AllowUserToDeleteRows = $false
  $grid.AllowUserToOrderColumns = $true
  $grid.AllowUserToResizeRows = $false
  $grid.AutoSizeRowsMode = [System.Windows.Forms.DataGridViewAutoSizeRowsMode]::AllCells
  $grid.AutoSizeColumnsMode = [System.Windows.Forms.DataGridViewAutoSizeColumnsMode]::Fill
  $grid.BackgroundColor = [System.Drawing.Color]::White
  $grid.BorderStyle = [System.Windows.Forms.BorderStyle]::None
  $grid.CellBorderStyle = [System.Windows.Forms.DataGridViewCellBorderStyle]::SingleHorizontal
  $grid.GridColor = [System.Drawing.Color]::FromArgb(232, 232, 232)
  $grid.EnableHeadersVisualStyles = $false
  $grid.ColumnHeadersBorderStyle = [System.Windows.Forms.DataGridViewHeaderBorderStyle]::Single
  $grid.ColumnHeadersHeightSizeMode = [System.Windows.Forms.DataGridViewColumnHeadersHeightSizeMode]::DisableResizing
  $grid.ColumnHeadersHeight = 32
  $grid.ColumnHeadersDefaultCellStyle.BackColor = [System.Drawing.Color]::FromArgb(243, 243, 243)
  $grid.ColumnHeadersDefaultCellStyle.ForeColor = [System.Drawing.Color]::FromArgb(40, 40, 40)
  $grid.ColumnHeadersDefaultCellStyle.Font = $uiFontBold
  $grid.ColumnHeadersDefaultCellStyle.Padding = New-Object System.Windows.Forms.Padding(4, 0, 4, 0)
  $grid.ColumnHeadersDefaultCellStyle.SelectionBackColor = [System.Drawing.Color]::FromArgb(243, 243, 243)
  $grid.DefaultCellStyle.Padding = New-Object System.Windows.Forms.Padding(4, 3, 4, 3)
  $grid.DefaultCellStyle.SelectionBackColor = [System.Drawing.Color]::FromArgb(204, 228, 247)
  $grid.DefaultCellStyle.SelectionForeColor = [System.Drawing.Color]::Black
  $grid.DefaultCellStyle.WrapMode = [System.Windows.Forms.DataGridViewTriState]::True
  $grid.MultiSelect = $true
  $grid.ReadOnly = $false
  $grid.RowHeadersVisible = $false
  $grid.SelectionMode = [System.Windows.Forms.DataGridViewSelectionMode]::FullRowSelect
  $grid.ShowCellToolTips = $true

  $columnSpecs = @(
    @{ Name = "Status"; Header = "Status"; Weight = 8 },
    @{ Name = "Xref"; Header = "XREF"; Weight = 15 },
    @{ Name = "Drawing"; Header = "In Drawing"; Weight = 19 },
    @{ Name = "SavedPath"; Header = "Current Saved Path"; Weight = 26 },
    @{ Name = "NewPath"; Header = "New Saved Path (editable)"; Weight = 25 }
  )
  foreach ($spec in $columnSpecs) {
    $column = New-Object System.Windows.Forms.DataGridViewTextBoxColumn
    $column.Name = $spec.Name
    $column.HeaderText = $spec.Header
    $column.FillWeight = $spec.Weight
    $column.ReadOnly = ($spec.Name -ne "NewPath")
    $column.SortMode = [System.Windows.Forms.DataGridViewColumnSortMode]::Automatic
    [void]$grid.Columns.Add($column)
  }
  $grid.Columns["NewPath"].DefaultCellStyle.BackColor = [System.Drawing.Color]::FromArgb(255, 252, 236)
  $chooseColumn = New-Object System.Windows.Forms.DataGridViewButtonColumn
  $chooseColumn.Name = "Choose"
  $chooseColumn.HeaderText = ""
  $chooseColumn.Text = "Choose..."
  $chooseColumn.UseColumnTextForButtonValue = $true
  $chooseColumn.FillWeight = 7
  $chooseColumn.MinimumWidth = 86
  $chooseColumn.ReadOnly = $false
  [void]$grid.Columns.Add($chooseColumn)

  foreach ($occurrence in $sortedRows) {
    $drawingName = [IO.Path]::GetFileName([string]$occurrence.SourceDwg)
    $drawingInfo = $drawings[$occurrence.DrawingKey]
    $drawingLabel = if ($drawingInfo.IsSelected) { $drawingName } else { "$drawingName (referenced by $($drawingInfo.ReferencedBy))" }
    $xrefLabel = [string]$occurrence.Name
    if ($occurrence.IsOverlay) { $xrefLabel += " (overlay)" }
    $savedPathLabel = if ([string]::IsNullOrWhiteSpace($occurrence.SavedPath)) { "<empty>" } else { [string]$occurrence.SavedPath }
    $rowIndex = $grid.Rows.Add(
      $occurrence.Status,
      $xrefLabel,
      $drawingLabel,
      $savedPathLabel,
      "",
      "Choose..."
    )
    $row = $grid.Rows[$rowIndex]
    $row.Tag = $occurrence
    $row.Cells["SavedPath"].ToolTipText = $savedPathLabel
    $row.Cells["Drawing"].ToolTipText = [string]$occurrence.SourceDwg
    if ($occurrence.Status -ne "Found") {
      $row.Cells["Status"].Style.ForeColor = $dangerColor
      $row.Cells["Status"].Style.Font = $uiFontBold
      $row.Cells["Status"].Style.BackColor = [System.Drawing.Color]::FromArgb(253, 236, 236)
    }
    if (-not $occurrence.Editable) {
      $row.DefaultCellStyle.ForeColor = [System.Drawing.SystemColors]::GrayText
      $row.Cells["Choose"] = New-Object System.Windows.Forms.DataGridViewTextBoxCell
      $row.Cells["Choose"].Value = "Read only"
      $row.Cells["Choose"].ReadOnly = $true
      $row.Cells["NewPath"].Value = $occurrence.ReadOnlyReason
      $row.Cells["NewPath"].ReadOnly = $true
      $row.Cells["NewPath"].Style.BackColor = [System.Drawing.Color]::White
    }
  }
  $xrefLayout.Controls.Add($gridFrame, 0, 3)

  $xrefActions = New-FlowRow
  $xrefActions.Margin = New-Object System.Windows.Forms.Padding(0)
  $chooseSelectedButton = New-ToolbarButton "Choose Path for Selected Rows..."
  $clearXrefButton = New-ToolbarButton "Clear New Path on Selected Rows"
  $xrefActions.Controls.Add($chooseSelectedButton)
  $xrefActions.Controls.Add($clearXrefButton)
  $xrefActions.Controls.Add((New-InlineLabel "Tip: hold Ctrl or Shift to select several rows."))
  $xrefActions.Controls[$xrefActions.Controls.Count - 1].ForeColor = $mutedColor
  $xrefLayout.Controls.Add($xrefActions, 0, 4)

  # --- TAB 2: LAYERS (FREEZE / THAW / DELETE) ---
  $tabLayers = New-Object System.Windows.Forms.TabPage
  $tabLayers.Text = "Layers: Freeze / Thaw / Delete ($($allSortedLayers.Count))"
  $tabLayers.Padding = New-Object System.Windows.Forms.Padding(12)
  $tabLayers.BackColor = [System.Drawing.Color]::White
  $tabs.TabPages.Add($tabLayers)

  $layersOuter = New-Object System.Windows.Forms.TableLayoutPanel
  $layersOuter.Dock = [System.Windows.Forms.DockStyle]::Fill
  $layersOuter.ColumnCount = 1
  $layersOuter.RowCount = 4
  [void]$layersOuter.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle([System.Windows.Forms.SizeType]::Percent, 100)))
  [void]$layersOuter.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::AutoSize)))
  [void]$layersOuter.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::AutoSize)))
  [void]$layersOuter.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::AutoSize)))
  [void]$layersOuter.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::Percent, 100)))
  $tabLayers.Controls.Add($layersOuter)

  $layersIntroText = "Sort layers into Freeze, Thaw, or Delete. Changes apply only to the $($files.Count) selected discipline DWG(s) " + [char]0x2014 + " never to referenced XREF DWGs."
  $lblLayersIntro = New-TextLabel $layersIntroText $uiFontSemibold ([System.Drawing.Color]::Empty)
  $layersOuter.Controls.Add($lblLayersIntro, 0, 0)

  $layerNoticeDefaultText = "Protected: 0, Defpoints, and XREF-dependent layers (names containing |) can be frozen or thawed but never deleted."
  $lblLayerNotice = New-TextLabel $layerNoticeDefaultText $null $mutedColor
  $lblLayerNotice.Margin = New-Object System.Windows.Forms.Padding(0, 0, 0, 10)
  $layersOuter.Controls.Add($lblLayerNotice, 0, 1)

  $layerToolbar = New-FlowRow
  $layerToolbar.Controls.Add((New-InlineLabel "Filter layers:"))
  $txtLayerFilter = New-Object System.Windows.Forms.TextBox
  $txtLayerFilter.Width = 280
  $txtLayerFilter.Margin = New-Object System.Windows.Forms.Padding(0, 4, 6, 0)
  $layerToolbar.Controls.Add($txtLayerFilter)
  $btnClearLayerFilter = New-ToolbarButton "Clear" 70
  $btnClearLayerFilter.Margin = New-Object System.Windows.Forms.Padding(0, 2, 18, 2)
  $layerToolbar.Controls.Add($btnClearLayerFilter)
  $chkHideXrefLayers = New-Object System.Windows.Forms.CheckBox
  $chkHideXrefLayers.Text = "Hide XREF-dependent layers (|)"
  $chkHideXrefLayers.AutoSize = $true
  $chkHideXrefLayers.Margin = New-Object System.Windows.Forms.Padding(0, 6, 0, 0)
  $layerToolbar.Controls.Add($chkHideXrefLayers)
  $layersOuter.Controls.Add($layerToolbar, 0, 2)
  $toolTips.SetToolTip($txtLayerFilter, "Filters the Available list. Freeze All / Thaw All / Delete All move only the layers currently shown.")
  $toolTips.SetToolTip($chkHideXrefLayers, "Hide layers that come from attached XREFs (Xref|Layer) so this drawing's own layers are easier to find.")

  # Main grid: Available (spans 3 rows) | move buttons | Freeze / Thaw / Delete buckets
  $layerLayout = New-Object System.Windows.Forms.TableLayoutPanel
  $layerLayout.Dock = [System.Windows.Forms.DockStyle]::Fill
  $layerLayout.Margin = New-Object System.Windows.Forms.Padding(0)
  $layerLayout.ColumnCount = 3
  $layerLayout.RowCount = 3
  [void]$layerLayout.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle([System.Windows.Forms.SizeType]::Percent, 45)))
  [void]$layerLayout.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle([System.Windows.Forms.SizeType]::Absolute, 222)))
  [void]$layerLayout.ColumnStyles.Add((New-Object System.Windows.Forms.ColumnStyle([System.Windows.Forms.SizeType]::Percent, 55)))
  [void]$layerLayout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::Percent, 33.33)))
  [void]$layerLayout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::Percent, 33.33)))
  [void]$layerLayout.RowStyles.Add((New-Object System.Windows.Forms.RowStyle([System.Windows.Forms.SizeType]::Percent, 33.34)))
  $layersOuter.Controls.Add($layerLayout, 0, 3)

  function New-LayerBucket {
    param([hashtable]$Theme, [System.Windows.Forms.Padding]$Margin)
    $frame = New-Object System.Windows.Forms.Panel
    $frame.Dock = [System.Windows.Forms.DockStyle]::Fill
    $frame.Margin = $Margin
    $frame.Padding = New-Object System.Windows.Forms.Padding(1)
    $frame.BackColor = $borderColor

    $header = New-Object System.Windows.Forms.Label
    $header.Dock = [System.Windows.Forms.DockStyle]::Top
    $header.Height = 30
    $header.TextAlign = [System.Drawing.ContentAlignment]::MiddleLeft
    $header.Padding = New-Object System.Windows.Forms.Padding(8, 0, 8, 0)
    $header.Font = $uiFontBold
    $header.BackColor = $Theme.HeaderBack
    $header.ForeColor = $Theme.HeaderFore
    $header.AutoEllipsis = $true

    $list = New-Object System.Windows.Forms.ListBox
    $list.Dock = [System.Windows.Forms.DockStyle]::Fill
    $list.BorderStyle = [System.Windows.Forms.BorderStyle]::None
    $list.SelectionMode = "MultiExtended"
    $list.IntegralHeight = $false
    $list.HorizontalScrollbar = $true
    $list.BackColor = $Theme.ListBack

    $listHost = New-Object System.Windows.Forms.Panel
    $listHost.Dock = [System.Windows.Forms.DockStyle]::Fill
    $listHost.Padding = New-Object System.Windows.Forms.Padding(6, 4, 2, 2)
    $listHost.BackColor = $Theme.ListBack
    $listHost.Controls.Add($list)

    $frame.Controls.Add($header)
    $frame.Controls.Add($listHost)
    $listHost.BringToFront()
    return [pscustomobject]@{ Frame = $frame; Header = $header; List = $list }
  }

  function New-MoveButtonGroup {
    param([string]$Verb, [System.Drawing.Color]$Accent)
    # 2 x 2 grid: [Verb >] [Verb All >>] over [< Remove] [<< Remove All], centered in its row.
    $flow = New-Object System.Windows.Forms.TableLayoutPanel
    $flow.ColumnCount = 2
    $flow.RowCount = 2
    $flow.AutoSize = $true
    $flow.AutoSizeMode = [System.Windows.Forms.AutoSizeMode]::GrowAndShrink
    $flow.Anchor = [System.Windows.Forms.AnchorStyles]::None
    $flow.Margin = New-Object System.Windows.Forms.Padding(0)

    $makeButton = {
      param([string]$Text, [bool]$Emphasis, [int]$Column, [int]$Row)
      $b = New-Object System.Windows.Forms.Button
      $b.Text = $Text
      $b.Size = New-Object System.Drawing.Size(98, 28)
      $b.Margin = New-Object System.Windows.Forms.Padding(2)
      $b.TextAlign = [System.Drawing.ContentAlignment]::MiddleCenter
      if ($Emphasis) {
        $b.Font = $uiFontBold
        $b.ForeColor = $Accent
      }
      $flow.Controls.Add($b, $Column, $Row)
      return $b
    }

    $btnAdd = & $makeButton "$Verb $chevronRight" $true 0 0
    $btnAddAll = & $makeButton "$Verb All $chevronRightDouble" $false 1 0
    $btnRem = & $makeButton "$chevronLeft Remove" $false 0 1
    $btnRemAll = & $makeButton "$chevronLeftDouble Remove All" $false 1 1

    $toolTips.SetToolTip($btnAdd, "Move the selected Available layers to $Verb.")
    $toolTips.SetToolTip($btnAddAll, "Move every layer currently shown in Available to $Verb.")
    $toolTips.SetToolTip($btnRem, "Return the selected $Verb layers to Available (or double-click / press Delete).")
    $toolTips.SetToolTip($btnRemAll, "Return all $Verb layers to Available.")

    return [pscustomobject]@{
      Panel     = $flow
      Add       = $btnAdd
      AddAll    = $btnAddAll
      Remove    = $btnRem
      RemoveAll = $btnRemAll
    }
  }

  $bucketGap = New-Object System.Windows.Forms.Padding(0, 0, 0, 8)
  $bucketLast = New-Object System.Windows.Forms.Padding(0)

  $availableBucket = New-LayerBucket $themeAvailable $bucketLast
  $lblAvailable = $availableBucket.Header
  $listAvailable = $availableBucket.List
  $layerLayout.Controls.Add($availableBucket.Frame, 0, 0)
  $layerLayout.SetRowSpan($availableBucket.Frame, 3)

  $freezeBucket = New-LayerBucket $themeFreeze $bucketGap
  $lblFreeze = $freezeBucket.Header
  $listToFreeze = $freezeBucket.List
  $thawBucket = New-LayerBucket $themeThaw $bucketGap
  $lblThaw = $thawBucket.Header
  $listToThaw = $thawBucket.List
  $deleteBucket = New-LayerBucket $themeDelete $bucketLast
  $lblDelete = $deleteBucket.Header
  $listToDelete = $deleteBucket.List
  $layerLayout.Controls.Add($freezeBucket.Frame, 2, 0)
  $layerLayout.Controls.Add($thawBucket.Frame, 2, 1)
  $layerLayout.Controls.Add($deleteBucket.Frame, 2, 2)

  $freezeBtns = New-MoveButtonGroup "Freeze" $themeFreeze.HeaderFore
  $thawBtns = New-MoveButtonGroup "Thaw" $themeThaw.HeaderFore
  $deleteBtns = New-MoveButtonGroup "Delete" $dangerColor
  $layerLayout.Controls.Add($freezeBtns.Panel, 1, 0)
  $layerLayout.Controls.Add($thawBtns.Panel, 1, 1)
  $layerLayout.Controls.Add($deleteBtns.Panel, 1, 2)
  $toolTips.SetToolTip($deleteBtns.Add, "Move the selected Available layers to Delete. The layer AND every object on it will be erased. Protected layers are skipped.")

  # --- STATE REFRESH HELPERS ---
  $refreshApplyState = {
    $changedRows = @($sortedRows | Where-Object { $_.Editable -and -not [string]::IsNullOrWhiteSpace($_.NewPath) })
    $xrefCount = $changedRows.Count
    $freezeCount = $layersToFreezeSet.Count
    $thawCount = $layersToThawSet.Count
    $deleteCount = $layersToDeleteSet.Count
    $totalChanges = $xrefCount + $freezeCount + $thawCount + $deleteCount

    $applyButton.Enabled = $totalChanges -gt 0
    $applyButton.BackColor = if ($totalChanges -gt 0) { $(if ($deleteCount -gt 0) { $dangerColor } else { $accentColor }) } else { $accentDisabledColor }
    $applyButton.Text = if ($totalChanges -gt 0) { "Apply Changes ($totalChanges)" } else { "Apply Changes" }

    $parts = New-Object 'System.Collections.Generic.List[string]'
    if ($xrefCount -gt 0) { $parts.Add("$xrefCount XREF path(s)") }
    if ($freezeCount -gt 0) { $parts.Add("Freeze $freezeCount") }
    if ($thawCount -gt 0) { $parts.Add("Thaw $thawCount") }
    if ($deleteCount -gt 0) { $parts.Add("Delete $deleteCount (layer + objects)") }

    if ($parts.Count -eq 0) {
      $pendingSummaryLabel.Text = "No changes queued yet. Edit XREF paths or move layers to Freeze, Thaw, or Delete."
      $pendingSummaryLabel.ForeColor = [System.Drawing.Color]::DimGray
      $form.Text = "Modify XREFs & Layers"
    }
    else {
      $summaryText = (@($parts | ForEach-Object { $_ }) -join "  |  ")
      $pendingSummaryLabel.Text = "Pending: $summaryText"
      $pendingSummaryLabel.ForeColor = if ($deleteCount -gt 0) { $dangerColor } else { [System.Drawing.SystemColors]::ControlText }
      $form.Text = "Modify XREFs & Layers - $summaryText"
    }
  }

  # --- XREF TAB HANDLERS ---
  $setRowNewPath = {
    param($row, [string]$newPath)
    $occurrence = $row.Tag
    if ($null -eq $occurrence -or -not $occurrence.Editable) { return }
    $newPath = ConvertTo-XrefRelativePath -SourceDwg ([string]$occurrence.SourceDwg) -TargetPath $newPath
    $occurrence.NewPath = $newPath
    $cell = $row.Cells["NewPath"]
    $cell.Value = $newPath
    $cell.ToolTipText = $newPath
    $fullPath = Resolve-XrefFullPath -SourceDwg ([string]$occurrence.SourceDwg) -SavedPath $newPath
    if ($fullPath -and $fullPath -ine $newPath) { $cell.ToolTipText = "$newPath`r`n$fullPath" }
    $cell.Style.ForeColor = [System.Drawing.Color]::Empty
    if ($newPath -and -not (Test-XrefSavedPathFound -SourceDwg $occurrence.SourceDwg -SavedPath $newPath -AutoCadResolved $false)) {
      $cell.Style.ForeColor = [System.Drawing.Color]::DarkRed
      $cell.ToolTipText = "$newPath - no file is at this path from this drawing's folder"
    }
  }

  $getRowsSharingPath = {
    param($row)
    $targets = New-Object 'System.Collections.Generic.List[object]'
    $targets.Add($row)
    if ($sameXrefCheck.Checked -and $null -ne $row.Tag) {
      foreach ($otherRow in $grid.Rows) {
        if ($otherRow.Index -eq $row.Index -or $null -eq $otherRow.Tag) { continue }
        if ($otherRow.Tag.Editable -and $otherRow.Tag.IdentityKey -eq $row.Tag.IdentityKey) {
          $targets.Add($otherRow)
        }
      }
    }
    return , @($targets | ForEach-Object { $_ })
  }

  $pickReplacementPath = {
    param($occurrence, [string]$title)
    $dialog = New-Object System.Windows.Forms.OpenFileDialog
    $dialog.Title = $title
    $dialog.Filter = "DWG files (*.dwg)|*.dwg"
    $dialog.Multiselect = $false
    $dialog.CheckFileExists = $true
    $dialog.CheckPathExists = $true
    $dialog.RestoreDirectory = $true
    $candidateDirectory = ""
    $currentFullPath = Resolve-XrefFullPath -SourceDwg ([string]$occurrence.SourceDwg) -SavedPath ([string]$occurrence.NewPath)
    if ($currentFullPath) {
      $candidateDirectory = Get-ParentDirectory -Path $currentFullPath
    }
    if (-not $candidateDirectory) {
      $candidateDirectory = Find-ProjectXrefsFolder -HostDwg ([string]$occurrence.SourceDwg)
    }
    if (-not $candidateDirectory) {
      $candidateDirectory = Get-ParentDirectory -Path ([string]$occurrence.SourceDwg)
    }
    $dialog.InitialDirectory = Resolve-DialogInitialDirectory -CandidatePath $candidateDirectory -FallbackPath $inputFolder
    if ($dialog.ShowDialog($form) -eq [System.Windows.Forms.DialogResult]::OK) {
      return [IO.Path]::GetFullPath($dialog.FileName)
    }
    return ""
  }

  $grid.add_CellContentClick({
      param($sender, $eventArgs)
      if ($eventArgs.RowIndex -lt 0 -or $eventArgs.ColumnIndex -lt 0) { return }
      if ($grid.Columns[$eventArgs.ColumnIndex].Name -ne "Choose") { return }
      $row = $grid.Rows[$eventArgs.RowIndex]
      $occurrence = $row.Tag
      if ($null -eq $occurrence -or -not $occurrence.Editable) { return }

      $chosenPath = & $pickReplacementPath $occurrence "Choose replacement DWG for $($occurrence.Name)"
      if ($chosenPath) {
        foreach ($targetRow in (& $getRowsSharingPath $row)) { & $setRowNewPath $targetRow $chosenPath }
        & $refreshApplyState
      }
    })

  $activeEditTextBox = $null
  $onEditTextChanged = {
    if ($null -eq $grid.CurrentCell -or $grid.Columns[$grid.CurrentCell.ColumnIndex].Name -ne "NewPath") { return }
    $liveText = if ($null -ne $activeEditTextBox) { ([string]$activeEditTextBox.Text).Trim() } else { "" }
    if ($liveText) {
      $applyButton.Enabled = $true
      $applyButton.BackColor = if ($layersToDeleteSet.Count -gt 0) { $dangerColor } else { $accentColor }
    }
    else {
      & $refreshApplyState
    }
  }

  $grid.add_EditingControlShowing({
      param($sender, $eventArgs)
      if ($null -ne $activeEditTextBox) {
        $activeEditTextBox.remove_TextChanged($onEditTextChanged)
        $activeEditTextBox = $null
      }
      if ($eventArgs.Control -is [System.Windows.Forms.TextBox]) {
        $activeEditTextBox = $eventArgs.Control
        $activeEditTextBox.add_TextChanged($onEditTextChanged)
      }
    })

  $grid.add_CellEndEdit({
      param($sender, $eventArgs)
      if ($eventArgs.RowIndex -lt 0 -or $eventArgs.ColumnIndex -lt 0) { return }
      if ($grid.Columns[$eventArgs.ColumnIndex].Name -ne "NewPath") { return }
      $row = $grid.Rows[$eventArgs.RowIndex]
      $occurrence = $row.Tag
      if ($null -eq $occurrence -or -not $occurrence.Editable) { return }

      $typedPath = ([string]$row.Cells["NewPath"].Value).Trim().Trim('"').Replace('/', '\')
      if ($typedPath -eq [string]$occurrence.NewPath) {
        & $setRowNewPath $row $typedPath
        return
      }
      if ($typedPath -and $typedPath -notmatch '\.dwg$') {
        & $setRowNewPath $row ([string]$occurrence.NewPath)
        [System.Windows.Forms.MessageBox]::Show(
          $form,
          "An XREF path has to end in .dwg.",
          "Modify XREFs & Layers",
          [System.Windows.Forms.MessageBoxButtons]::OK,
          [System.Windows.Forms.MessageBoxIcon]::Warning
        ) | Out-Null
        return
      }
      $sharedPath = $typedPath
      $typedFullPath = Resolve-XrefFullPath -SourceDwg ([string]$occurrence.SourceDwg) -SavedPath $typedPath
      if ($typedFullPath) { $sharedPath = $typedFullPath }
      foreach ($targetRow in (& $getRowsSharingPath $row)) { & $setRowNewPath $targetRow $sharedPath }
      & $refreshApplyState
    })

  $chooseSelectedButton.add_Click({
      $targetRows = @($grid.SelectedRows | Where-Object { $_.Visible -and $null -ne $_.Tag -and $_.Tag.Editable })
      if ($targetRows.Count -eq 0) {
        [System.Windows.Forms.MessageBox]::Show(
          $form,
          "Select one or more editable XREF rows first. Hold Ctrl or Shift to select several.",
          "Modify XREFs & Layers",
          [System.Windows.Forms.MessageBoxButtons]::OK,
          [System.Windows.Forms.MessageBoxIcon]::Information
        ) | Out-Null
        return
      }
      $chosenPath = & $pickReplacementPath $targetRows[0].Tag "Choose replacement DWG for $($targetRows.Count) selected row(s)"
      if ($chosenPath) {
        foreach ($targetRow in $targetRows) { & $setRowNewPath $targetRow $chosenPath }
        & $refreshApplyState
      }
    })

  $clearXrefButton.add_Click({
      foreach ($row in @($grid.SelectedRows)) { & $setRowNewPath $row "" }
      & $refreshApplyState
    })

  $applyXrefFilter = {
    $needle = $filterBox.Text.Trim().ToLowerInvariant()
    [void]$grid.EndEdit()
    $grid.CurrentCell = $null
    foreach ($row in $grid.Rows) {
      $occurrence = $row.Tag
      if ($null -eq $occurrence) { continue }
      $visible = -not ($notFoundCheck.Checked -and $occurrence.Status -eq "Found")
      if ($visible -and $needle) {
        $haystack = "$($occurrence.Name) $($occurrence.SavedPath) $($occurrence.SourceDwg) $($occurrence.NewPath)".ToLowerInvariant()
        $visible = $haystack.Contains($needle)
      }
      $row.Visible = $visible
    }
  }
  $filterBox.add_TextChanged({ & $applyXrefFilter })
  $notFoundCheck.add_CheckedChanged({ & $applyXrefFilter })

  # --- LAYERS TAB HANDLERS ---
  $updateLayerButtons = {
    $hasAvailSel = $listAvailable.SelectedItems.Count -gt 0
    $hasAvailItems = $listAvailable.Items.Count -gt 0

    $freezeBtns.Add.Enabled = $hasAvailSel
    $freezeBtns.AddAll.Enabled = $hasAvailItems
    $freezeBtns.Remove.Enabled = $listToFreeze.SelectedItems.Count -gt 0
    $freezeBtns.RemoveAll.Enabled = $listToFreeze.Items.Count -gt 0

    $thawBtns.Add.Enabled = $hasAvailSel
    $thawBtns.AddAll.Enabled = $hasAvailItems
    $thawBtns.Remove.Enabled = $listToThaw.SelectedItems.Count -gt 0
    $thawBtns.RemoveAll.Enabled = $listToThaw.Items.Count -gt 0

    $deleteBtns.Add.Enabled = $hasAvailSel
    $deleteBtns.AddAll.Enabled = $hasAvailItems
    $deleteBtns.Remove.Enabled = $listToDelete.SelectedItems.Count -gt 0
    $deleteBtns.RemoveAll.Enabled = $listToDelete.Items.Count -gt 0
  }

  $refreshLayerLists = {
    $filterText = if ($null -eq $txtLayerFilter.Text) { "" } else { $txtLayerFilter.Text.Trim() }

    $selAvail = @($listAvailable.SelectedItems | ForEach-Object { $_.ToString() })
    $selFreeze = @($listToFreeze.SelectedItems | ForEach-Object { $_.ToString() })
    $selThaw = @($listToThaw.SelectedItems | ForEach-Object { $_.ToString() })
    $selDelete = @($listToDelete.SelectedItems | ForEach-Object { $_.ToString() })

    $availableLayers = @($allSortedLayers | Where-Object {
        -not $layersToFreezeSet.Contains($_) -and
        -not $layersToThawSet.Contains($_) -and
        -not $layersToDeleteSet.Contains($_)
      })
    $unsortedAvailableCount = $availableLayers.Count
    if ($chkHideXrefLayers.Checked) {
      $availableLayers = @($availableLayers | Where-Object { -not $_.Contains('|') })
    }
    if (-not [string]::IsNullOrWhiteSpace($filterText)) {
      $availableLayers = @($availableLayers | Where-Object { $_.IndexOf($filterText, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 })
    }

    $freezeSorted = @($layersToFreezeSet | Sort-Object)
    $thawSorted = @($layersToThawSet | Sort-Object)
    $deleteSorted = @($layersToDeleteSet | Sort-Object)

    $listAvailable.BeginUpdate()
    $listAvailable.Items.Clear()
    if ($availableLayers.Count -gt 0) { $listAvailable.Items.AddRange([object[]]$availableLayers) }
    $listAvailable.EndUpdate()

    $listToFreeze.BeginUpdate()
    $listToFreeze.Items.Clear()
    if ($freezeSorted.Count -gt 0) { $listToFreeze.Items.AddRange([object[]]$freezeSorted) }
    $listToFreeze.EndUpdate()

    $listToThaw.BeginUpdate()
    $listToThaw.Items.Clear()
    if ($thawSorted.Count -gt 0) { $listToThaw.Items.AddRange([object[]]$thawSorted) }
    $listToThaw.EndUpdate()

    $listToDelete.BeginUpdate()
    $listToDelete.Items.Clear()
    if ($deleteSorted.Count -gt 0) { $listToDelete.Items.AddRange([object[]]$deleteSorted) }
    $listToDelete.EndUpdate()

    foreach ($item in $selAvail) { $i = $listAvailable.Items.IndexOf($item); if ($i -ge 0) { $listAvailable.SetSelected($i, $true) } }
    foreach ($item in $selFreeze) { $i = $listToFreeze.Items.IndexOf($item); if ($i -ge 0) { $listToFreeze.SetSelected($i, $true) } }
    foreach ($item in $selThaw) { $i = $listToThaw.Items.IndexOf($item); if ($i -ge 0) { $listToThaw.SetSelected($i, $true) } }
    foreach ($item in $selDelete) { $i = $listToDelete.Items.IndexOf($item); if ($i -ge 0) { $listToDelete.SetSelected($i, $true) } }

    $lblAvailable.Text = if ($availableLayers.Count -eq $unsortedAvailableCount) {
      "Available layers  ($unsortedAvailableCount)"
    }
    else {
      "Available layers  ($($availableLayers.Count) shown of $unsortedAvailableCount)"
    }
    $lblFreeze.Text = "Freeze  ($($freezeSorted.Count))"
    $lblThaw.Text = "Thaw  ($($thawSorted.Count))"
    $lblDelete.Text = "Delete layer + all objects on it  ($($deleteSorted.Count))"
    & $updateLayerButtons
    & $refreshApplyState
  }

  $moveToDeleteBucket = {
    param([string[]]$CandidateLayers)
    $skippedProtected = New-Object 'System.Collections.Generic.List[string]'
    $addedCount = 0
    foreach ($layerName in $CandidateLayers) {
      if (Test-IsProtectedDeleteLayer $layerName) {
        $skippedProtected.Add($layerName)
        continue
      }
      [void]$layersToFreezeSet.Remove($layerName)
      [void]$layersToThawSet.Remove($layerName)
      [void]$layersToDeleteSet.Add($layerName)
      $addedCount++
    }
    if ($skippedProtected.Count -gt 0) {
      $lblLayerNotice.ForeColor = $dangerColor
      $lblLayerNotice.Text = "Skipped $($skippedProtected.Count) protected layer(s) " + [char]0x2014 + " 0, Defpoints, and XREF-dependent (|) layers can be frozen or thawed but never deleted."
      if ($addedCount -eq 0) {
        [System.Windows.Forms.MessageBox]::Show(
          $form,
          "Protected layers (0, Defpoints, and XREF-dependent layers containing '|') cannot be deleted. You can still freeze or thaw them.",
          "Modify XREFs & Layers",
          [System.Windows.Forms.MessageBoxButtons]::OK,
          [System.Windows.Forms.MessageBoxIcon]::Information
        ) | Out-Null
      }
    }
    else {
      $lblLayerNotice.ForeColor = $mutedColor
      $lblLayerNotice.Text = $layerNoticeDefaultText
    }
    & $refreshLayerLists
    $listAvailable.Focus()
  }

  $txtLayerFilter.add_TextChanged({ & $refreshLayerLists })
  $chkHideXrefLayers.add_CheckedChanged({ & $refreshLayerLists })
  $btnClearLayerFilter.add_Click({
      $txtLayerFilter.Text = ""
      $txtLayerFilter.Focus()
    })

  $listAvailable.add_SelectedIndexChanged({ & $updateLayerButtons })
  $listToFreeze.add_SelectedIndexChanged({ & $updateLayerButtons })
  $listToThaw.add_SelectedIndexChanged({ & $updateLayerButtons })
  $listToDelete.add_SelectedIndexChanged({ & $updateLayerButtons })

  # Freeze buttons
  $freezeBtns.Add.add_Click({
      foreach ($item in @($listAvailable.SelectedItems | ForEach-Object { $_.ToString() })) {
        [void]$layersToThawSet.Remove($item)
        [void]$layersToDeleteSet.Remove($item)
        [void]$layersToFreezeSet.Add($item)
      }
      & $refreshLayerLists
      $listAvailable.Focus()
    })
  $freezeBtns.AddAll.add_Click({
      foreach ($item in @($listAvailable.Items | ForEach-Object { $_.ToString() })) {
        [void]$layersToThawSet.Remove($item)
        [void]$layersToDeleteSet.Remove($item)
        [void]$layersToFreezeSet.Add($item)
      }
      & $refreshLayerLists
      $listAvailable.Focus()
    })
  $freezeBtns.Remove.add_Click({
      foreach ($item in @($listToFreeze.SelectedItems | ForEach-Object { $_.ToString() })) {
        [void]$layersToFreezeSet.Remove($item)
      }
      & $refreshLayerLists
      $listToFreeze.Focus()
    })
  $freezeBtns.RemoveAll.add_Click({
      $layersToFreezeSet.Clear()
      & $refreshLayerLists
      $listAvailable.Focus()
    })

  # Thaw buttons
  $thawBtns.Add.add_Click({
      foreach ($item in @($listAvailable.SelectedItems | ForEach-Object { $_.ToString() })) {
        [void]$layersToFreezeSet.Remove($item)
        [void]$layersToDeleteSet.Remove($item)
        [void]$layersToThawSet.Add($item)
      }
      & $refreshLayerLists
      $listAvailable.Focus()
    })
  $thawBtns.AddAll.add_Click({
      foreach ($item in @($listAvailable.Items | ForEach-Object { $_.ToString() })) {
        [void]$layersToFreezeSet.Remove($item)
        [void]$layersToDeleteSet.Remove($item)
        [void]$layersToThawSet.Add($item)
      }
      & $refreshLayerLists
      $listAvailable.Focus()
    })
  $thawBtns.Remove.add_Click({
      foreach ($item in @($listToThaw.SelectedItems | ForEach-Object { $_.ToString() })) {
        [void]$layersToThawSet.Remove($item)
      }
      & $refreshLayerLists
      $listToThaw.Focus()
    })
  $thawBtns.RemoveAll.add_Click({
      $layersToThawSet.Clear()
      & $refreshLayerLists
      $listAvailable.Focus()
    })

  # Delete buttons
  $deleteBtns.Add.add_Click({
      $selected = @($listAvailable.SelectedItems | ForEach-Object { $_.ToString() })
      & $moveToDeleteBucket $selected
    })
  $deleteBtns.AddAll.add_Click({
      $visible = @($listAvailable.Items | ForEach-Object { $_.ToString() })
      & $moveToDeleteBucket $visible
    })
  $deleteBtns.Remove.add_Click({
      foreach ($item in @($listToDelete.SelectedItems | ForEach-Object { $_.ToString() })) {
        [void]$layersToDeleteSet.Remove($item)
      }
      & $refreshLayerLists
      $listToDelete.Focus()
    })
  $deleteBtns.RemoveAll.add_Click({
      $layersToDeleteSet.Clear()
      & $refreshLayerLists
      $listAvailable.Focus()
    })

  # Ctrl+A selects every item in any layer list.
  $selectAllInList = {
    param($sender, $e)
    if ($e.Control -and $e.KeyCode -eq [System.Windows.Forms.Keys]::A) {
      $sender.BeginUpdate()
      for ($i = 0; $i -lt $sender.Items.Count; $i++) { $sender.SetSelected($i, $true) }
      $sender.EndUpdate()
      & $updateLayerButtons
      $e.Handled = $true
      $e.SuppressKeyPress = $true
    }
  }
  foreach ($layerList in @($listAvailable, $listToFreeze, $listToThaw, $listToDelete)) {
    $layerList.add_KeyDown($selectAllInList)
  }

  # Double-click & keyboard Delete/Backspace to remove from buckets
  $listToFreeze.add_DoubleClick({ $freezeBtns.Remove.PerformClick() })
  $listToThaw.add_DoubleClick({ $thawBtns.Remove.PerformClick() })
  $listToDelete.add_DoubleClick({ $deleteBtns.Remove.PerformClick() })

  $listToFreeze.add_KeyDown({
      param($sender, $e)
      if ($e.KeyCode -eq [System.Windows.Forms.Keys]::Delete -or $e.KeyCode -eq [System.Windows.Forms.Keys]::Back) {
        $freezeBtns.Remove.PerformClick()
        $e.Handled = $true
      }
    })
  $listToThaw.add_KeyDown({
      param($sender, $e)
      if ($e.KeyCode -eq [System.Windows.Forms.Keys]::Delete -or $e.KeyCode -eq [System.Windows.Forms.Keys]::Back) {
        $thawBtns.Remove.PerformClick()
        $e.Handled = $true
      }
    })
  $listToDelete.add_KeyDown({
      param($sender, $e)
      if ($e.KeyCode -eq [System.Windows.Forms.Keys]::Delete -or $e.KeyCode -eq [System.Windows.Forms.Keys]::Back) {
        $deleteBtns.Remove.PerformClick()
        $e.Handled = $true
      }
    })

  # Choose sensible starting tab
  if ($InitialTab -ieq "layers" -or $sortedRows.Count -eq 0 -or ($notFoundRowCount -eq 0 -and ($layersToFreezeSet.Count + $layersToThawSet.Count + $layersToDeleteSet.Count) -gt 0)) {
    $tabs.SelectedTab = $tabLayers
  }
  else {
    $tabs.SelectedTab = $tabXrefs
  }

  $applyButton.add_Click({
      if ($grid.IsCurrentCellInEditMode) {
        [void]$grid.EndEdit()
      }
      $pendingXrefs = @($sortedRows | Where-Object { $_.Editable -and -not [string]::IsNullOrWhiteSpace($_.NewPath) })
      if ($pendingXrefs.Count -eq 0 -and ($layersToFreezeSet.Count + $layersToThawSet.Count + $layersToDeleteSet.Count) -eq 0) {
        & $refreshApplyState
        return
      }
      if ($layersToDeleteSet.Count -gt 0) {
        $deletePreview = @($layersToDeleteSet | Sort-Object)
        $previewLines = @($deletePreview | Select-Object -First 12) -join "`r`n  - "
        if ($deletePreview.Count -gt 12) {
          $previewLines += "`r`n  ... and $($deletePreview.Count - 12) more"
        }
        $confirmMsg = "You are about to PERMANENTLY DELETE $($deletePreview.Count) layer(s) and ALL objects on them (Model Space, Paper Space, and inside blocks) in $($files.Count) selected discipline DWG(s):`r`n`r`n  - $previewLines`r`n`r`nReferenced XREF DWGs will NOT have layers deleted.`r`n`r`nContinue and save changes?"
        $confirmResult = [System.Windows.Forms.MessageBox]::Show(
          $form,
          $confirmMsg,
          "Confirm Layer Deletion",
          [System.Windows.Forms.MessageBoxButtons]::YesNo,
          [System.Windows.Forms.MessageBoxIcon]::Warning,
          [System.Windows.Forms.MessageBoxDefaultButton]::Button2
        )
        if ($confirmResult -ne [System.Windows.Forms.DialogResult]::Yes) {
          return
        }
      }
      $form.DialogResult = [System.Windows.Forms.DialogResult]::OK
      $form.Close()
    })

  # Fit the dialog to the primary screen's working area, then center it.
  $screenArea = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
  $form.MinimumSize = New-Object System.Drawing.Size([Math]::Min(960, $screenArea.Width - 20), [Math]::Min(620, $screenArea.Height - 20))
  $form.Size = New-Object System.Drawing.Size([Math]::Min(1280, $screenArea.Width - 40), [Math]::Min(820, $screenArea.Height - 40))
  Move-FormToPrimaryScreen $form

  $form.add_Shown({
      Set-TextBoxCueBanner $filterBox "Search XREF name, drawing, or path"
      Set-TextBoxCueBanner $txtLayerFilter "Type part of a layer name"
      $grid.ClearSelection()
      Show-FormWindow $form
      $form.Activate()
      $form.BringToFront()
      $form.TopMost = $false
    })

  & $refreshLayerLists

  Write-Host "PROGRESS: Waiting for Modify XREFs & Layers selections..."
  Write-Host "PROGRESS: Modify XREFs & Layers dialog should be visible on the primary display."
  Write-Host "PROGRESS: TRACE branch=xrefs_and_layers_dialog"
  if ($form.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
    Write-Host "PROGRESS: CANCELLED: Modify XREFs & Layers cancelled."
    exit 2
  }

  $changedOccurrences = @($sortedRows | Where-Object { $_.Editable -and -not [string]::IsNullOrWhiteSpace($_.NewPath) })
  $layersToFreeze = @($layersToFreezeSet | Sort-Object)
  $layersToThaw = @($layersToThawSet | Sort-Object)
  $layersToDelete = @($layersToDeleteSet | Sort-Object)

  $hasLayerChanges = ($layersToFreeze.Count + $layersToThaw.Count + $layersToDelete.Count) -gt 0
  if ($changedOccurrences.Count -eq 0 -and -not $hasLayerChanges) {
    Write-Host "PROGRESS: No XREF or layer changes were selected."
    exit 0
  }

  # ---------------- 4) BUILD PER-DWG UPDATE PLANS ----------------
  # Layer operations apply ONLY to selected discipline DWGs (IsSelected = $true).
  # XREF path updates apply to whichever drawing owns the XREF (selected or referenced).
  $plansByDwg = @{}
  foreach ($occurrence in $changedOccurrences) {
    $dwgKey = [string]$occurrence.DrawingKey
    if (-not $plansByDwg.ContainsKey($dwgKey)) {
      $plansByDwg[$dwgKey] = [pscustomobject]@{
        SourceDwg   = [string]$occurrence.SourceDwg
        IsSelected  = [bool]$drawings[$dwgKey].IsSelected
        XrefUpdates = New-Object 'System.Collections.Generic.List[object]'
      }
    }
    $plansByDwg[$dwgKey].XrefUpdates.Add([pscustomobject]@{
        Name    = [string]$occurrence.Name
        NewPath = [string]$occurrence.NewPath
      })
  }
  if ($hasLayerChanges) {
    foreach ($file in $files) {
      $dwgKey = ([string]$file).ToLowerInvariant()
      if (-not $plansByDwg.ContainsKey($dwgKey)) {
        $plansByDwg[$dwgKey] = [pscustomobject]@{
          SourceDwg   = [string]$file
          IsSelected  = $true
          XrefUpdates = New-Object 'System.Collections.Generic.List[object]'
        }
      }
    }
  }

  # ---------------- 5) UNIFIED UPDATE PHASE (FAST .NET SINGLE-SESSION + LISP FALLBACK) ----------------
  function Test-DwgOpenInAutoCad {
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
      catch {}
    }
    return $false
  }

  $allPlans = @($plansByDwg.Values | Sort-Object SourceDwg)
  $plans = @()
  $fallbackPlans = New-Object 'System.Collections.Generic.List[object]'
  $failedDrawings = New-Object 'System.Collections.Generic.List[string]'
  $failedDetails = New-Object 'System.Collections.Generic.List[object]'
  $updatedXrefCount = 0

  foreach ($candidatePlan in $allPlans) {
    $candidatePath = [string]$candidatePlan.SourceDwg
    if (Test-DwgOpenInAutoCad -DwgPath $candidatePath) {
      $openName = [IO.Path]::GetFileName($candidatePath)
      $openReason = "Drawing is open in AutoCAD. Close it in AutoCAD and run Modify XREFs & Layers again."
      Write-Host "PROGRESS: ERROR: $openName - $openReason"
      $failedDrawings.Add($openName)
      $failedDetails.Add([pscustomobject]@{ Name = $openName; Reason = $openReason })
    }
    else {
      $plans += $candidatePlan
    }
  }

  if ($plans.Count -gt 0 -and $stagedWorkerDll -and (Test-Path -LiteralPath $stagedWorkerDll -PathType Leaf)) {
    Write-Host "PROGRESS: Fast-updating $($plans.Count) drawing(s)..."
    $manifestPath = Join-Path $tempRoot "fast_update_manifest.tsv"
    $fastUpdateOutPath = Join-Path $tempRoot "fast_update_out.tsv"
    $fastUpdateScrPath = Join-Path $tempRoot "fast_update.scr"
    $fastUpdateOutLog = Join-Path $tempRoot "fast_update.out.txt"
    $fastUpdateErrLog = Join-Path $tempRoot "fast_update.err.txt"

    $manifestLines = New-Object 'System.Collections.Generic.List[string]'
    foreach ($plan in $plans) {
      $src = [string]$plan.SourceDwg
      $manifestLines.Add("DWG`t$src")
      foreach ($x in @($plan.XrefUpdates | ForEach-Object { $_ })) {
        $manifestLines.Add("XREF`t$src`t$($x.Name)`t$($x.NewPath)")
      }
      if ($plan.IsSelected) {
        foreach ($l in $layersToDelete) { $manifestLines.Add("DELETE`t$src`t$l") }
        foreach ($l in $layersToFreeze) { $manifestLines.Add("FREEZE`t$src`t$l") }
        foreach ($l in $layersToThaw) { $manifestLines.Add("THAW`t$src`t$l") }
      }
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($manifestPath, [string[]]@($manifestLines | ForEach-Object { $_ }), $utf8NoBom)

    $dllForAcad = $stagedWorkerDll -replace '\\', '/'
    $fastUpdateScript = @(Get-AcadTrustedLoadScriptLines -LoadLines @("(command `"_.NETLOAD`" `"$dllForAcad`")")) + @(
      "ACIESXLSFASTUPDATE",
      "_.QUIT", "_Y"
    )
    Set-Content -LiteralPath $fastUpdateScrPath -Value ($fastUpdateScript -join "`r`n") -Encoding ASCII

    $env:ACIES_XLS_UPDATE_MANIFEST = $manifestPath
    $env:ACIES_XLS_UPDATE_OUT = $fastUpdateOutPath
    $fastUpdateTimeout = [Math]::Max($ProcessTimeoutSeconds, 60 + 20 * $plans.Count)
    $fastUpdResult = Invoke-AcadCoreBatch -ScriptPath $fastUpdateScrPath -OutLog $fastUpdateOutLog -ErrLog $fastUpdateErrLog -TimeoutSeconds $fastUpdateTimeout
    Remove-Item Env:\ACIES_XLS_UPDATE_MANIFEST -ErrorAction SilentlyContinue
    Remove-Item Env:\ACIES_XLS_UPDATE_OUT -ErrorAction SilentlyContinue

    if (-not $fastUpdResult.TimedOut -and (Test-Path -LiteralPath "$fastUpdateOutPath.ready" -PathType Leaf) -and (Test-Path -LiteralPath $fastUpdateOutPath -PathType Leaf)) {
      $rowsByDwg = @{}
      foreach ($line in @(Get-Content -LiteralPath $fastUpdateOutPath -Encoding UTF8)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $parts = @($line -split "`t", 7)
        while ($parts.Count -lt 7) { $parts += "" }
        $key = $parts[0].ToLowerInvariant()
        if (-not $rowsByDwg.ContainsKey($key)) {
          $rowsByDwg[$key] = New-Object 'System.Collections.Generic.List[object]'
        }
        $rowsByDwg[$key].Add([pscustomobject]@{
            OpType = $parts[1]
            Name   = $parts[2]
            Exists = $parts[3]
            Action = $parts[4]
            Result = $parts[5]
            Detail = $parts[6]
          })
      }

      foreach ($plan in $plans) {
        $key = ([string]$plan.SourceDwg).ToLowerInvariant()
        $planXrefs = @($plan.XrefUpdates | ForEach-Object { $_ })
        $planFreeze = if ($plan.IsSelected) { $layersToFreeze } else { @() }
        $planThaw = if ($plan.IsSelected) { $layersToThaw } else { @() }
        $planDelete = if ($plan.IsSelected) { $layersToDelete } else { @() }
        $dwgRows = if ($rowsByDwg.ContainsKey($key)) { @($rowsByDwg[$key] | ForEach-Object { $_ }) } else { @() }
        $verification = Test-UnifiedUpdateAttempt `
          -Rows $dwgRows `
          -ExpectedXrefUpdates $planXrefs `
          -FreezeLayers $planFreeze `
          -ThawLayers $planThaw `
          -DeleteLayers $planDelete
        if ($verification.Success) {
          $updatedXrefCount += $planXrefs.Count
        }
        else {
          $fallbackPlans.Add($plan)
        }
      }
    }
    else {
      foreach ($plan in $plans) { $fallbackPlans.Add($plan) }
    }
  }
  else {
    foreach ($plan in $plans) { $fallbackPlans.Add($plan) }
  }

  $lispPlans = @($fallbackPlans | ForEach-Object { $_ })
  if ($lispPlans.Count -gt 0) {
  $updateLspPath = Join-Path $tempRoot "update_unified.lsp"
  $updateScrPath = Join-Path $tempRoot "update_unified.scr"
  $updateLspForAcad = $updateLspPath -replace '\\', '/'

  $updateLisp = @'
(vl-load-com)

(defun _acies-read-plan-rows (path / file line tabPos op rest tabPos2 arg1 arg2 items)
  (setq file (open path "r"))
  (if file
    (progn
      (while (setq line (read-line file))
        (setq tabPos (vl-string-search (chr 9) line))
        (if tabPos
          (progn
            (setq op (substr line 1 tabPos))
            (setq rest (substr line (+ tabPos 2)))
            (setq tabPos2 (vl-string-search (chr 9) rest))
            (if tabPos2
              (progn
                (setq arg1 (substr rest 1 tabPos2))
                (setq arg2 (substr rest (+ tabPos2 2)))
              )
              (progn
                (setq arg1 rest)
                (setq arg2 "")
              )
            )
            (setq items (cons (list op arg1 arg2) items))
          )
        )
      )
      (close file)
      (reverse items)
    )
  )
)

(defun _acies-flags (record / pair)
  (setq pair (assoc 70 record))
  (if pair (cdr pair) 0)
)

(defun _acies-color62 (record / pair)
  (setq pair (assoc 62 record))
  (if pair (cdr pair) 0)
)

(defun _acies-frozenp (record)
  (/= 0 (logand (_acies-flags record) 1))
)

(defun _acies-saved-path (record)
  (if (and record (assoc 1 record)) (cdr (assoc 1 record)) "")
)

(defun _acies-escape-wildcards (text / result index char)
  (setq result "")
  (setq index 1)
  (while (<= index (strlen text))
    (setq char (substr text index 1))
    (if (vl-string-search char "#@.*?~[]-,`")
      (setq result (strcat result "`" char))
      (setq result (strcat result char))
    )
    (setq index (1+ index))
  )
  result
)

(defun _acies-log (report opType name exists action result detail / tab)
  (setq tab (chr 9))
  (write-line
    (strcat opType tab name tab exists tab action tab result tab detail)
    report
  )
)

(defun _acies-is-protected-delete-layer (layName / upper)
  (setq upper (strcase layName))
  (or (= upper "0")
      (= upper "DEFPOINTS")
      (not (null (vl-string-search "|" layName))))
)

(defun _acies-set-layer-flags (layName clearBits setBits / ent rec flags nextFlags nextRec)
  (setq ent (tblobjname "LAYER" layName))
  (if ent
    (progn
      (setq rec (entget ent))
      (setq flags (_acies-flags rec))
      (setq nextFlags (logior (- flags (logand flags clearBits)) setBits))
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

(defun _acies-set-layer-on (layName / ent rec col nextRec)
  (setq ent (tblobjname "LAYER" layName))
  (if ent
    (progn
      (setq rec (entget ent))
      (setq col (_acies-color62 rec))
      (if (< col 0)
        (progn
          (setq nextRec (subst (cons 62 (abs col)) (assoc 62 rec) rec))
          (if (entmod nextRec) T nil)
        )
        T
      )
    )
    nil
  )
)

(defun _acies-switch-clayer-to-zero ()
  ; Thaw (bit 1) and unlock (bit 4) layer 0 via DXF and turn it on, then set CLAYER.
  (_acies-set-layer-flags "0" 5 0)
  (_acies-set-layer-on "0")
  (setvar "CLAYER" "0")
)

(defun _acies-set-layer-frozen (layName shouldFreeze)
  (if shouldFreeze
    (_acies-set-layer-flags layName 0 1)
    (_acies-set-layer-flags layName 1 0)
  )
)

(defun _acies-update-xref-path (report name newPath / record flags oldPath actual)
  (setq record (tblsearch "BLOCK" name))
  (if (null record)
    (_acies-log report "XREF" name "F" "PATH" "NOT_FOUND" "")
    (progn
      (setq flags (_acies-flags record))
      (setq oldPath (_acies-saved-path record))
      (cond
        ((= 0 (logand flags 12))
          (_acies-log report "XREF" name "T" "PATH" "NOT_XREF" "")
        )
        ((/= 0 (logand flags 16))
          (_acies-log report "XREF" name "T" "PATH" "READ_ONLY_DEPENDENT" oldPath)
        )
        ((= (strcase oldPath) (strcase newPath))
          (_acies-log report "XREF" name "T" "PATH" "ALREADY_SET" oldPath)
        )
        (T
          (command "_.-XREF" "_Path" (_acies-escape-wildcards name) newPath)
          (while (= 1 (logand 1 (getvar "CMDACTIVE"))) (command ""))
          (setq actual (_acies-saved-path (tblsearch "BLOCK" name)))
          (cond
            ((= (strcase actual) (strcase newPath))
              (_acies-log report "XREF" name "T" "PATH" "UPDATED" actual)
            )
            ((= (strcase actual) (strcase oldPath))
              (_acies-log report "XREF" name "T" "PATH" "UPDATE_FAILED" actual)
            )
            (T
              (_acies-log report "XREF" name "T" "PATH" "VERIFY_FAILED" actual)
            )
          )
        )
      )
    )
  )
)

(defun _acies-delete-layer (report layName / rec exists wasCur wasLock action deletedAfter)
  (setq rec (tblsearch "LAYER" layName))
  (setq exists (if rec T nil))
  (cond
    ((not exists)
      (_acies-log report "DELETE" layName "F" "NOT_FOUND" "T" "")
    )
    ((_acies-is-protected-delete-layer layName)
      (_acies-log report "DELETE" layName "T" "SKIP_PROTECTED" "F" "")
    )
    (T
      (setq action "")
      (setq wasCur (= (strcase layName) (strcase (getvar "CLAYER"))))
      (setq wasLock (/= 0 (logand (_acies-flags rec) 4)))
      (if wasCur
        (progn
          (_acies-switch-clayer-to-zero)
          (setq action (strcat action "SWITCH_CLAYER;"))
        )
      )
      (if wasLock
        (progn
          (_acies-set-layer-flags layName 4 0)
          (setq action (strcat action "UNLOCK_DXF;"))
        )
      )
      (command "_.-LAYDEL" "_Name" layName "")
      (if (= 1 (logand 1 (getvar "CMDACTIVE")))
        (command "_Yes")
      )
      (while (= 1 (logand 1 (getvar "CMDACTIVE"))) (command ""))
      (setq deletedAfter (null (tblsearch "LAYER" layName)))
      (if deletedAfter
        (setq action (strcat action "LAYDEL_OK;"))
        (setq action (strcat action "LAYDEL_FAILED;"))
      )
      (_acies-log report "DELETE" layName "T" action (if deletedAfter "T" "F") "")
    )
  )
)

(defun _acies-freeze-layer (report layName deleteSet / rec exists wasCur wasFroz action rec2 resFroz)
  (if (member (strcase layName) deleteSet)
    (_acies-log report "FREEZE" layName "?" "CONFLICT_DELETE_WINS" "?" "")
    (progn
      (setq rec (tblsearch "LAYER" layName))
      (setq exists (if rec T nil))
      (setq wasCur (if exists (= (strcase layName) (strcase (getvar "CLAYER"))) nil))
      (setq wasFroz (if exists (_acies-frozenp rec) nil))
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
          (if wasCur
            (progn
              (_acies-switch-clayer-to-zero)
              (setq action (strcat action "SWITCH_CLAYER;"))
            )
          )
          (if (_acies-set-layer-frozen layName T)
            (setq action (strcat action "FREEZE_DXF;"))
            (setq action (strcat action "FREEZE_DXF_FAILED;"))
          )
          (setq rec2 (tblsearch "LAYER" layName))
          (setq resFroz (if (and rec2 (_acies-frozenp rec2)) "T" "F"))
        )
      )
      (_acies-log report "FREEZE" layName (if exists "T" "F") action resFroz "")
    )
  )
)

(defun _acies-thaw-layer (report layName deleteSet freezeSet / rec exists wasFroz action rec2 resFroz)
  (cond
    ((member (strcase layName) deleteSet)
      (_acies-log report "THAW" layName "?" "CONFLICT_DELETE_WINS" "?" "")
    )
    ((member (strcase layName) freezeSet)
      (_acies-log report "THAW" layName "?" "CONFLICT_FREEZE_WINS" "?" "")
    )
    (T
      (setq rec (tblsearch "LAYER" layName))
      (setq exists (if rec T nil))
      (setq wasFroz (if exists (_acies-frozenp rec) nil))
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
          (if (_acies-set-layer-frozen layName nil)
            (setq action "THAW_DXF;")
            (setq action "THAW_DXF_FAILED;")
          )
          (setq rec2 (tblsearch "LAYER" layName))
          (setq resFroz (if (and rec2 (_acies-frozenp rec2)) "T" "F"))
        )
      )
      (_acies-log report "THAW" layName (if exists "T" "F") action resFroz "")
    )
  )
)

(defun c:ACIESUNIFIEDUPDATE (/ planPath reportPath rows report xrefRows deleteRows freezeRows thawRows deleteSet freezeSet item saveAfter saveStatus)
  (setvar "CMDECHO" 0)
  (setq planPath (getenv "ACIES_UNIFIED_UPDATE_PLAN"))
  (setq reportPath (getenv "ACIES_UNIFIED_UPDATE_OUT"))
  (setq rows (_acies-read-plan-rows planPath))
  (setq xrefRows nil deleteRows nil freezeRows nil thawRows nil)
  (foreach item rows
    (cond
      ((= (car item) "XREF")   (setq xrefRows (cons item xrefRows)))
      ((= (car item) "DELETE") (setq deleteRows (cons (cadr item) deleteRows)))
      ((= (car item) "FREEZE") (setq freezeRows (cons (cadr item) freezeRows)))
      ((= (car item) "THAW")   (setq thawRows (cons (cadr item) thawRows)))
    )
  )
  (setq xrefRows (reverse xrefRows))
  (setq deleteRows (reverse deleteRows))
  (setq freezeRows (reverse freezeRows))
  (setq thawRows (reverse thawRows))
  (setq deleteSet (mapcar 'strcase deleteRows))
  (setq freezeSet (mapcar 'strcase freezeRows))

  (setq report (open reportPath "w"))
  (if report
    (progn
      ; 1) XREF path updates first (reloads XREFs before layer state changes)
      (foreach item xrefRows
        (_acies-update-xref-path report (cadr item) (caddr item))
      )
      ; 2) Delete layers + all objects on them
      (foreach layName deleteRows
        (_acies-delete-layer report layName)
      )
      ; 3) Freeze layers
      (foreach layName freezeRows
        (_acies-freeze-layer report layName deleteSet)
      )
      ; 4) Thaw layers
      (foreach layName thawRows
        (_acies-thaw-layer report layName deleteSet freezeSet)
      )
      ; 5) Save once
      (command "_.QSAVE")
      (setq saveAfter (getvar "DBMOD"))
      (setq saveStatus (if (= saveAfter 0) "SAVE_OK" (strcat "SAVE_FAILED_DBMOD=" (itoa saveAfter))))
      (_acies-log report "SAVE" "<DWG_SAVE>" "T" "QSAVE" saveStatus "")
      (close report)
    )
  )
  (princ)
)
(princ)
'@
  Set-Content -LiteralPath $updateLspPath -Value $updateLisp -Encoding Default
  $updateScript = @(Get-AcadTrustedLoadScriptLines -LoadLines @("(load `"$updateLspForAcad`")")) + @(
    "ACIESUNIFIEDUPDATE",
    "(if (/= 0 (getvar `"DBMOD`")) (command `"_.QUIT`" `"_Y`") (command `"_.QUIT`"))"
  )
  Set-Content -LiteralPath $updateScrPath -Value ($updateScript -join "`r`n") -Encoding Default

  $MaxUpdateAttemptsPerFile = 2

  for ($planIndex = 0; $planIndex -lt $lispPlans.Count; $planIndex++) {
    $plan = $lispPlans[$planIndex]
    $dwgName = [IO.Path]::GetFileName([string]$plan.SourceDwg)
    $planXrefs = @($plan.XrefUpdates | ForEach-Object { $_ })
    $planFreeze = if ($plan.IsSelected) { $layersToFreeze } else { @() }
    $planThaw = if ($plan.IsSelected) { $layersToThaw } else { @() }
    $planDelete = if ($plan.IsSelected) { $layersToDelete } else { @() }

    $planLines = New-Object 'System.Collections.Generic.List[string]'
    foreach ($x in $planXrefs) { $planLines.Add("XREF`t$($x.Name)`t$($x.NewPath)") }
    foreach ($l in $planDelete) { $planLines.Add("DELETE`t$l`t") }
    foreach ($l in $planFreeze) { $planLines.Add("FREEZE`t$l`t") }
    foreach ($l in $planThaw) { $planLines.Add("THAW`t$l`t") }

    $planPath = Join-Path $tempRoot ("plan-" + [guid]::NewGuid().ToString("N") + ".tsv")
    @($planLines | ForEach-Object { $_ }) | Set-Content -LiteralPath $planPath -Encoding Default

    $fileSucceeded = $false
    for ($attempt = 1; $attempt -le $MaxUpdateAttemptsPerFile -and -not $fileSucceeded; $attempt++) {
      Write-Host "PROGRESS: Updating $($planIndex + 1) of $($lispPlans.Count): $dwgName (attempt $attempt of $MaxUpdateAttemptsPerFile)"
      $reportPath = Join-Path $tempRoot ("update-" + [guid]::NewGuid().ToString("N") + ".tsv")
      $outLog = Join-Path $tempRoot "update.out.txt"
      $errLog = Join-Path $tempRoot "update.err.txt"

      $env:ACIES_UNIFIED_UPDATE_PLAN = $planPath
      $env:ACIES_UNIFIED_UPDATE_OUT = $reportPath
      $result = Invoke-AcadCore -DwgPath $plan.SourceDwg -ScriptPath $updateScrPath -OutLog $outLog -ErrLog $errLog -TimeoutSeconds $ProcessTimeoutSeconds
      Remove-Item Env:\ACIES_UNIFIED_UPDATE_PLAN -ErrorAction SilentlyContinue
      Remove-Item Env:\ACIES_UNIFIED_UPDATE_OUT -ErrorAction SilentlyContinue

      $attemptRows = Get-UnifiedUpdateReportRows -ReportPath $reportPath
      $verification = Test-UnifiedUpdateAttempt `
        -Rows $attemptRows `
        -ExpectedXrefUpdates $planXrefs `
        -FreezeLayers $planFreeze `
        -ThawLayers $planThaw `
        -DeleteLayers $planDelete

      $attemptReason = ""
      if ($result.TimedOut) {
        $attemptReason = "Timed out after $ProcessTimeoutSeconds seconds."
      }
      elseif (-not $verification.Success) {
        $attemptReason = $verification.Reason
      }
      else {
        $fileSucceeded = $true
        $updatedXrefCount += $planXrefs.Count
      }

      if ($fileSucceeded) { continue }

      if ($attempt -lt $MaxUpdateAttemptsPerFile) {
        Write-Host "PROGRESS: Verification failed for $dwgName on attempt $attempt of ${MaxUpdateAttemptsPerFile}: $attemptReason"
        Start-Sleep -Seconds 2
        continue
      }

      Write-AcadOutputTail -Label $dwgName -Paths @($outLog, $errLog)
      $failedDrawings.Add($dwgName)
      $failedDetails.Add([pscustomobject]@{ Name = $dwgName; Reason = $attemptReason })
    }
  }
  }

  if ($failedDrawings.Count -gt 0) {
    $first = $failedDetails[0]
    $failedSummary = "$($failedDrawings.Count) of $($allPlans.Count) drawing(s) could not be fully verified. First failure: $($first.Name) :: $($first.Reason)"
    Write-Host "PROGRESS: ERROR: $failedSummary"
    exit 1
  }

  $summaryParts = New-Object 'System.Collections.Generic.List[string]'
  if ($updatedXrefCount -gt 0) { $summaryParts.Add("$updatedXrefCount XREF path(s)") }
  if ($layersToFreeze.Count -gt 0) { $summaryParts.Add("$($layersToFreeze.Count) layer(s) frozen") }
  if ($layersToThaw.Count -gt 0) { $summaryParts.Add("$($layersToThaw.Count) layer(s) thawed") }
  if ($layersToDelete.Count -gt 0) { $summaryParts.Add("$($layersToDelete.Count) layer(s) deleted") }
  $detailSuffix = if ($summaryParts.Count -gt 0) { " (" + ((@($summaryParts | ForEach-Object { $_ }) -join ", ")) + ")" } else { "" }

  Write-Host "PROGRESS: Successfully updated $($plans.Count) drawing(s)$detailSuffix."
  if ($inputFolder) {
    Write-Host "PROGRESS: OUTPUT_FOLDER: $inputFolder"
  }
}
finally {
  Remove-Item Env:\ACIES_XREF_SCAN_OUT -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_LAYER_SCAN_OUT -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_UNIFIED_UPDATE_PLAN -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_UNIFIED_UPDATE_OUT -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_XLS_SCAN_LIST -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_XLS_SCAN_OUT -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_XLS_SCAN_ALL_LAYERS -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_XLS_UPDATE_MANIFEST -ErrorAction SilentlyContinue
  Remove-Item Env:\ACIES_XLS_UPDATE_OUT -ErrorAction SilentlyContinue
  try {
    $resolvedBase = [IO.Path]::GetFullPath($toolBase).TrimEnd('\')
    $resolvedTemp = [IO.Path]::GetFullPath($tempRoot).TrimEnd('\')
    if ($resolvedTemp.StartsWith($resolvedBase + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
      Remove-Item -LiteralPath $resolvedTemp -Recurse -Force -ErrorAction SilentlyContinue
    }
  }
  catch {}
}
