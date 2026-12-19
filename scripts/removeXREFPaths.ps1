param(
  [string]$AcadCore,
  [string]$DisciplineShort,
  [string]$FilesListPath = "",
  [string]$SourceManifestPath = "",
  [string]$DefaultDirectory = "",
  [string]$SelectionOutputPath = "",
  [int]$StripXrefs = 1,
  [int]$SetByLayer = 1,
  [int]$Purge = 1,
  [int]$Audit = 1,
  [int]$HatchColor = 1,
  [int]$MatchLayerState = 1,
  [int]$BindExplode = 1,
  [int]$SkipAcad = 0
)

# removeXrefPaths.ps1
# Process DWGs -> accoreconsole loads your .NET DLL via NETLOAD -> runs STRIPREFPATHS
# All feedback is sent to the console for the main application to display.

Write-Host "PROGRESS: Initializing script..."

# --- AUTOCAD VERSION DETECTION ---
. (Join-Path $PSScriptRoot 'AutoCadDiscovery.ps1')
if ($AcadCore -and (Test-Path -LiteralPath $AcadCore -PathType Leaf)) {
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

$scriptRoot = $PSScriptRoot

# Validation
if ([string]::IsNullOrEmpty($acadCore) -or -not (Test-Path -LiteralPath $acadCore -PathType Leaf)) {
  Write-Host "PROGRESS: ERROR: AutoCAD Core Console (2020 or newer) was not found."
  Write-Host "Choose your AutoCAD installation in the app's Settings."
  exit 1
}

$acadFramework = if ([Diagnostics.FileVersionInfo]::GetVersionInfo($acadCore).FileMajorPart -ge 25) { 'net8.0-windows' } else { 'net48' }
$prepareXrefsDll = Join-Path $scriptRoot "PrepareXrefs-bin\$acadFramework\PrepareXrefs.dll"
$hasPrepareXrefsDll = Test-Path -LiteralPath $prepareXrefsDll -PathType Leaf
$dll = $prepareXrefsDll
if (-not $hasPrepareXrefsDll -and $acadFramework -eq 'net8.0-windows') {
  $dll = Join-Path $scriptRoot "StripRefPaths.dll"
}

if ($StripXrefs -and -not (Test-Path -LiteralPath $dll -PathType Leaf)) {
  Write-Host "PROGRESS: ERROR: Required component 'PrepareXrefs.dll' ($acadFramework) not found at $dll"
  exit 1
}

# Relaunch in STA mode so Windows file dialogs work reliably.
if ([System.Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') {
  $ps = (Get-Process -Id $PID).Path
  $argsList = @("-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
  if ($AcadCore) { $argsList += @("-AcadCore", "`"$AcadCore`"") }
  if ($DisciplineShort) { $argsList += @("-DisciplineShort", "`"$DisciplineShort`"") }
  if ($FilesListPath) { $argsList += @("-FilesListPath", "`"$FilesListPath`"") }
  if ($SourceManifestPath) { $argsList += @("-SourceManifestPath", "`"$SourceManifestPath`"") }
  $argsList += @('-BindExplode', $BindExplode)
  if ($DefaultDirectory) { $argsList += @("-DefaultDirectory", "`"$DefaultDirectory`"") }
  if ($SelectionOutputPath) { $argsList += @("-SelectionOutputPath", "`"$SelectionOutputPath`"") }
  if ($PSBoundParameters.ContainsKey('StripXrefs')) { $argsList += @("-StripXrefs", $StripXrefs) }
  if ($PSBoundParameters.ContainsKey('SetByLayer')) { $argsList += @("-SetByLayer", $SetByLayer) }
  if ($PSBoundParameters.ContainsKey('Purge')) { $argsList += @("-Purge", $Purge) }
  if ($PSBoundParameters.ContainsKey('Audit')) { $argsList += @("-Audit", $Audit) }
  if ($PSBoundParameters.ContainsKey('HatchColor')) { $argsList += @("-HatchColor", $HatchColor) }
  if ($PSBoundParameters.ContainsKey('MatchLayerState')) { $argsList += @("-MatchLayerState", $MatchLayerState) }
  if ($PSBoundParameters.ContainsKey('SkipAcad')) { $argsList += @("-SkipAcad", $SkipAcad) }
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = $ps
  $psi.Arguments = ($argsList -join ' ')
  $psi.UseShellExecute = $false
  $psi.RedirectStandardOutput = $true
  $psi.RedirectStandardError = $true
  $psi.CreateNoWindow = $true
  $child = [System.Diagnostics.Process]::Start($psi)
  $outTask = $child.StandardOutput.ReadToEndAsync()
  $errTask = $child.StandardError.ReadToEndAsync()
  $child.WaitForExit()
  if ($outTask.Result) { [Console]::Out.Write($outTask.Result) }
  if ($errTask.Result) { [Console]::Error.Write($errTask.Result) }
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

function Get-DisciplineShort([string]$value) {
  $short = ($value -split '[,;/\s]')[0]
  if ([string]::IsNullOrWhiteSpace($short)) { return "E" }
  return $short.Trim().ToUpper()
}

function Join-PathParts([string[]]$parts) {
  if (-not $parts -or $parts.Count -eq 0) { return "" }
  # Filter out empty strings (from UNC path splitting)
  $nonEmpty = $parts | Where-Object { $_ }
  if ($nonEmpty.Count -eq 0) { return "" }

  # Check if original path was UNC (starts with \\)
  # If first two parts were empty, it was a UNC path
  $isUnc = ($parts.Count -ge 2 -and $parts[0] -eq "" -and $parts[1] -eq "")

  if ($isUnc) {
    # Rebuild UNC path: \\server\share\...
    return "\\" + ($nonEmpty -join "\")
  }
  else {
    # Regular path
    $path = $nonEmpty[0]
    for ($i = 1; $i -lt $nonEmpty.Count; $i++) {
      $path = Join-Path -Path $path -ChildPath $nonEmpty[$i]
    }
    return $path
  }
}

function Find-FolderIndex([string[]]$parts, [string]$name) {
  for ($i = 0; $i -lt $parts.Count; $i++) {
    if ($parts[$i] -ieq $name) { return $i }
  }
  return -1
}

function Get-SheetIdFromName([string]$name) {
  # Prefer sheet IDs that start with A (ex: A00-00), then fall back to
  # single-letter dash patterns (ex: E-1-02-100).
  $preferredPattern = '(?i)\bA\d{1,3}-\d{1,3}[A-Z]?\b'
  $preferredMatch = [regex]::Match($name, $preferredPattern)
  if ($preferredMatch.Success) { return $preferredMatch.Value.ToUpper() }

  $fallbackPattern = '(?i)\b[A-Z]-\d{1,3}-\d{2}-\d+\b'
  $fallbackMatch = [regex]::Match($name, $fallbackPattern)
  if ($fallbackMatch.Success) { return $fallbackMatch.Value.ToUpper() }

  return $null
}

function Get-CleanFileName([string]$name) {
  $invalid = [IO.Path]::GetInvalidFileNameChars()
  $clean = $name
  foreach ($char in $invalid) {
    $clean = $clean -replace [regex]::Escape($char), ''
  }
  $clean = $clean.Trim()
  if ([string]::IsNullOrWhiteSpace($clean)) { return "Sheet" }
  return $clean
}

function Ensure-ArchiveDirectory {
  param([Parameter(Mandatory = $true)][string]$TargetDir)

  $archiveDir = Join-Path -Path $TargetDir -ChildPath "Archive"
  if (-not (Test-Path -LiteralPath $archiveDir)) {
    New-Item -Path $archiveDir -ItemType Directory -Force | Out-Null
    Write-Host "PROGRESS: Created Archive folder at $archiveDir"
  }
  return $archiveDir
}

function Move-FileToArchive {
  param(
    [Parameter(Mandatory = $true)][string]$FilePath,
    [Parameter(Mandatory = $true)][string]$ArchiveRoot,
    [string]$Message = "Archived existing file to"
  )

  $item = Get-Item -LiteralPath $FilePath -ErrorAction Stop
  $archiveDir = Ensure-ArchiveDirectory -TargetDir $ArchiveRoot
  $timestamp = Get-Date -Format "yyyy-MM-dd_HH-mm-ss"
  $archiveName = "{0}_{1}{2}" -f $item.BaseName, $timestamp, $item.Extension
  $archivePath = Join-Path -Path $archiveDir -ChildPath $archiveName
  $suffix = 2
  while (Test-Path -LiteralPath $archivePath) {
    $archiveName = "{0}_{1}_{2}{3}" -f $item.BaseName, $timestamp, $suffix, $item.Extension
    $archivePath = Join-Path -Path $archiveDir -ChildPath $archiveName
    $suffix++
  }
  Move-Item -LiteralPath $item.FullName -Destination $archivePath
  Write-Host "PROGRESS: $Message $archiveName"
  return $archivePath
}

function New-IncomingWorkingCopy {
  param(
    [Parameter(Mandatory = $true)][string]$SourcePath,
    [Parameter(Mandatory = $true)][string]$TargetDir,
    [string]$SourceLabel = "source"
  )

  $incomingName = "__incoming__{0}{1}" -f ([guid]::NewGuid().ToString('N')), [IO.Path]::GetExtension($SourcePath)
  $incomingPath = Join-Path -Path $TargetDir -ChildPath $incomingName
  Copy-Item -LiteralPath $SourcePath -Destination $incomingPath -Force
  Write-Host "PROGRESS: Staged $SourceLabel in Xrefs as $incomingName"
  return $incomingPath
}

function Show-DwgFileDialog {
  param([string]$InitialDirectory = "")
  # Automated runs (tests, CI) set ACIES_NONINTERACTIVE=1. Nobody can answer a
  # picker there, and it would open in the last folder PowerShell used.
  if ($env:ACIES_NONINTERACTIVE -eq '1') {
    Write-Host "PROGRESS: Skipped the file picker because ACIES_NONINTERACTIVE is set."
    return $null
  }

  $dlg = New-Object System.Windows.Forms.OpenFileDialog
  $dlg.Title = "Select DWG files or ZIP archives"
  $dlg.Filter = "DWG files and ZIP archives (*.dwg;*.zip)|*.dwg;*.zip|DWG files (*.dwg)|*.dwg|ZIP archives (*.zip)|*.zip"
  $dlg.Multiselect = $true
  $dlg.CheckFileExists = $true
  $dlg.CheckPathExists = $true
  $dlg.RestoreDirectory = $true
  if ($InitialDirectory -and (Test-Path -LiteralPath $InitialDirectory)) {
    $dlg.InitialDirectory = $InitialDirectory
  }

  $owner = New-Object System.Windows.Forms.Form
  $owner.TopMost = $true
  $owner.ShowInTaskbar = $false
  $owner.FormBorderStyle = 'FixedToolWindow'
  $owner.StartPosition = 'Manual'
  $owner.Location = New-Object System.Drawing.Point(-32000, -32000)
  $owner.Size = New-Object System.Drawing.Size(1, 1)
  $owner.Opacity = 0
  try {
    Show-FormWindow $owner
    $owner.Activate()
    $result = $dlg.ShowDialog($owner)
  }
  finally {
    $owner.Close()
    $owner.Dispose()
  }
  if ($result -eq [System.Windows.Forms.DialogResult]::OK -and $dlg.FileNames.Count -gt 0) {
    return [string[]]$dlg.FileNames
  }
  return $null
}

function Show-ZipDwgDialog {
  param([Parameter(Mandatory = $true)][string]$ZipPath)
  # Automated runs (tests, CI) set ACIES_NONINTERACTIVE=1. Nobody can answer the
  # ZIP entry list or folder picker there.
  if ($env:ACIES_NONINTERACTIVE -eq '1') {
    Write-Host "PROGRESS: Skipped the ZIP drawing picker because ACIES_NONINTERACTIVE is set."
    return @()
  }

  Write-Host "PROGRESS: Reading drawings in ZIP: $([IO.Path]::GetFileName($ZipPath))"
  try {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
      $entryNames = @($zip.Entries | Where-Object {
        $_.Name -and ([IO.Path]::GetExtension($_.FullName) -ieq '.dwg')
      } | ForEach-Object { $_.FullName } | Sort-Object)
    }
    finally { $zip.Dispose() }
  }
  catch {
    Write-Host "PROGRESS: ERROR: Could not read ZIP '$ZipPath': $_"
    throw
  }

  if ($entryNames.Count -eq 0) {
    Write-Host "PROGRESS: No DWG files were found in ZIP: $([IO.Path]::GetFileName($ZipPath))"
    [System.Windows.Forms.MessageBox]::Show("No DWG files were found in $ZipPath", "Select DWGs from ZIP") | Out-Null
    return @()
  }

  $form = New-Object System.Windows.Forms.Form
  try {
    $form.Text = "Select DWGs from $([IO.Path]::GetFileName($ZipPath))"
    $form.Size = New-Object System.Drawing.Size(800, 520)
    $form.MinimumSize = New-Object System.Drawing.Size(600, 350)
    $form.StartPosition = 'CenterScreen'
    # PowerShell is launched hidden by the desktop app. The second, unowned
    # dialog can otherwise stay behind the app after the file picker closes.
    $form.TopMost = $true
    $form.ShowInTaskbar = $true
    $form.add_Shown({
      Show-FormWindow $form
      $form.Activate()
      $form.BringToFront()
      $list.Focus() | Out-Null
    })
    $label = New-Object System.Windows.Forms.Label
    $label.Text = 'Check the drawings you want to prepare as new backgrounds. Paths are shown as stored in the ZIP.'
    $label.Dock = 'Top'
    $label.Height = 35
    $list = New-Object System.Windows.Forms.CheckedListBox
    $list.Dock = 'Fill'
    $list.CheckOnClick = $true
    $list.HorizontalScrollbar = $true
    foreach ($entryName in $entryNames) { [void]$list.Items.Add($entryName) }
    $buttons = New-Object System.Windows.Forms.FlowLayoutPanel
    $buttons.Dock = 'Bottom'
    $buttons.Height = 45
    $buttons.FlowDirection = 'RightToLeft'
    $cancel = New-Object System.Windows.Forms.Button
    $cancel.Text = 'Cancel'
    $cancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
    $ok = New-Object System.Windows.Forms.Button
    $ok.Text = 'Use selected'
    $ok.AutoSize = $true
    $ok.DialogResult = [System.Windows.Forms.DialogResult]::OK
    $buttons.Controls.Add($cancel)
    $buttons.Controls.Add($ok)
    $form.Controls.Add($list)
    $form.Controls.Add($label)
    $form.Controls.Add($buttons)
    $form.AcceptButton = $ok
    $form.CancelButton = $cancel
    Write-Host "PROGRESS: Waiting for DWG selection from ZIP ($($entryNames.Count) drawing(s)). Check the 'Select DWGs from ZIP' window."
    if ($form.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
      Write-Host "PROGRESS: ZIP drawing selection cancelled."
      return @()
    }
    $selected = @($list.CheckedItems | ForEach-Object { [string]$_ })
    if ($selected.Count -eq 0) { return @() }

    $projectRoot = Get-ProjectRootFromArchPath -Path $ZipPath
    if (-not $projectRoot) {
      $folder = New-Object System.Windows.Forms.FolderBrowserDialog
      try {
        $folder.Description = 'Select the project root folder. Prepared drawings will go into its Xrefs subfolder.'
        $folder.SelectedPath = Split-Path -Parent $ZipPath
        Write-Host "PROGRESS: Waiting for project folder selection for ZIP drawings..."
        if ($folder.ShowDialog($form) -ne [System.Windows.Forms.DialogResult]::OK) { return @() }
        $projectRoot = $folder.SelectedPath
      }
      finally { $folder.Dispose() }
    }
    return @($selected | ForEach-Object {
      [pscustomobject]@{
        Kind = 'zipEntry'
        Path = ''
        ZipPath = [IO.Path]::GetFullPath($ZipPath)
        EntryName = $_ -replace '\\', '/'
        ProjectRoot = $projectRoot
        DisplayPath = "${ZipPath}::$_"
      }
    })
  }
  finally { $form.Dispose() }
}

function New-FileSourceItem {
  param([Parameter(Mandatory = $true)][string]$Path)

  return [pscustomobject]@{
    Kind = "file"
    Path = [IO.Path]::GetFullPath($Path)
    ZipPath = ""
    EntryName = ""
    ProjectRoot = ""
    DisplayPath = [IO.Path]::GetFullPath($Path)
    AddOnly = $false
    TargetName = ""
    TargetDir = ""
  }
}

function Get-SourceItemDisplayPath {
  param([Parameter(Mandatory = $true)]$SourceItem)

  if ($SourceItem.DisplayPath) { return [string]$SourceItem.DisplayPath }
  if ($SourceItem.Kind -eq "zipEntry") {
    return "{0}::{1}" -f $SourceItem.ZipPath, $SourceItem.EntryName
  }
  return [string]$SourceItem.Path
}

function Get-ProjectRootFromArchPath {
  param([string]$Path)

  $parts = ([IO.Path]::GetFullPath($Path)) -split '[\\/]'
  $archIndex = Find-FolderIndex $parts 'Arch'
  if ($archIndex -lt 0) { return "" }
  if ($archIndex -le 0) { return $parts[0] }
  return Join-PathParts $parts[0..($archIndex - 1)]
}

function Read-SourceManifest {
  param([string]$ManifestPath)

  if ([string]::IsNullOrWhiteSpace($ManifestPath) -or -not (Test-Path -LiteralPath $ManifestPath)) {
    return @()
  }

  $rawJson = Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8
  if ([string]::IsNullOrWhiteSpace($rawJson)) { return @() }
  $entries = $rawJson | ConvertFrom-Json
  $items = @()
  foreach ($entry in @($entries)) {
    $kind = if ($entry.kind) { [string]$entry.kind } else { "file" }
    if ($kind -eq "zipEntry") {
      $zipPath = [string]$entry.zipPath
      $entryName = ([string]$entry.entryName) -replace '\\', '/'
      if (
        [string]::IsNullOrWhiteSpace($zipPath) -or
        [string]::IsNullOrWhiteSpace($entryName) -or
        -not (Test-Path -LiteralPath $zipPath) -or
        ([IO.Path]::GetExtension($entryName) -ine ".dwg")
      ) {
        continue
      }
      $displayPath = if ($entry.displayPath) { [string]$entry.displayPath } else { "{0}::{1}" -f $zipPath, $entryName }
      $targetName = if ($entry.targetName) { [string]$entry.targetName } else { "" }
      $targetDir = if ($entry.targetDir) { [IO.Path]::GetFullPath([string]$entry.targetDir) } else { "" }
      $items += [pscustomobject]@{
        Kind = "zipEntry"
        Path = ""
        ZipPath = [IO.Path]::GetFullPath($zipPath)
        EntryName = $entryName
        ProjectRoot = if ($entry.projectRoot) { [IO.Path]::GetFullPath([string]$entry.projectRoot) } else { "" }
        DisplayPath = $displayPath
        AddOnly = $entry.addOnly -eq $true
        TargetName = $targetName
        TargetDir = $targetDir
      }
      continue
    }

    $path = [string]$entry.path
    if (
      [string]::IsNullOrWhiteSpace($path) -or
      -not (Test-Path -LiteralPath $path) -or
      ([IO.Path]::GetExtension($path) -ine ".dwg")
    ) {
      continue
    }
    $item = New-FileSourceItem -Path $path
    if ($entry.projectRoot) {
      $item.ProjectRoot = [IO.Path]::GetFullPath([string]$entry.projectRoot)
    }
    if ($entry.displayPath) {
      $item.DisplayPath = [string]$entry.displayPath
    }
    $item.AddOnly = $entry.addOnly -eq $true
    if ($entry.targetName) {
      $item.TargetName = [string]$entry.targetName
    }
    if ($entry.targetDir) {
      $item.TargetDir = [IO.Path]::GetFullPath([string]$entry.targetDir)
    }
    $items += $item
  }
  return @($items)
}

# Opens the DWG/ZIP picker, then the drawing list for each chosen ZIP. Returns
# nothing when the user cancels or picks nothing.
function Select-SourceItemsWithDialog {
  param([string]$InitialDirectory = "")

  Write-Host "PROGRESS: Opening DWG file picker..."
  $sourceSelections = Show-DwgFileDialog -InitialDirectory $InitialDirectory
  if (-not $sourceSelections -or @($sourceSelections).Count -eq 0) { return @() }

  $filesFromDialog = @(
    @($sourceSelections) |
      ForEach-Object { $_.ToString().Trim() } |
      Where-Object {
        $_ -and
        (Test-Path -LiteralPath $_) -and
        ([IO.Path]::GetExtension($_) -iin @('.dwg', '.zip'))
      } |
      ForEach-Object { [IO.Path]::GetFullPath($_) } |
      Select-Object -Unique
  )
  return @($filesFromDialog | ForEach-Object {
    if ([IO.Path]::GetExtension($_) -ieq '.zip') {
      Show-ZipDwgDialog -ZipPath $_
    }
    else { New-FileSourceItem -Path $_ }
  })
}

# Writes source items in the format Read-SourceManifest reads back.
function Write-SourceManifest {
  param(
    [object[]]$SourceItems = @(),
    [Parameter(Mandatory = $true)][string]$ManifestPath
  )

  $entries = @(@($SourceItems) | Where-Object { $_ } | ForEach-Object {
    if ($_.Kind -eq "zipEntry") {
      [ordered]@{
        kind = "zipEntry"
        zipPath = [string]$_.ZipPath
        entryName = [string]$_.EntryName
        projectRoot = [string]$_.ProjectRoot
        displayPath = [string]$_.DisplayPath
      }
    }
    else {
      [ordered]@{
        kind = "file"
        path = [string]$_.Path
        projectRoot = [string]$_.ProjectRoot
        displayPath = [string]$_.DisplayPath
      }
    }
  })
  $json = ConvertTo-Json -InputObject $entries -Depth 3
  [IO.File]::WriteAllText($ManifestPath, $json, (New-Object System.Text.UTF8Encoding($false)))
}

# The app asks for the drawings before a run waits for its turn, so a queued run
# starts without input. This mode only asks and records the answer.
if ($SelectionOutputPath) {
  $selectedItems = @(Select-SourceItemsWithDialog -InitialDirectory $DefaultDirectory)
  Write-SourceManifest -SourceItems $selectedItems -ManifestPath $SelectionOutputPath
  if ($selectedItems.Count -eq 0) {
    Write-Host "PROGRESS: Cancelled. No DWG files selected."
  }
  else {
    Write-Host "PROGRESS: Selected $($selectedItems.Count) DWG source(s)."
  }
  exit 0
}

function Resolve-SourceItemToWorkingSource {
  param(
    [Parameter(Mandatory = $true)]$SourceItem,
    [Parameter(Mandatory = $true)][string]$TempRoot
  )

  if ($SourceItem.Kind -eq "zipEntry") {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [System.IO.Compression.ZipFile]::OpenRead($SourceItem.ZipPath)
    try {
      $entry = $zip.Entries | Where-Object {
        ($_.FullName -replace '\\', '/') -ieq $SourceItem.EntryName
      } | Select-Object -First 1
      if (-not $entry) {
        throw "ZIP entry not found: $($SourceItem.EntryName)"
      }
      $zipKey = [IO.Path]::GetFullPath($SourceItem.ZipPath)
      $extractDir = $script:xrefExtractedArchives[$zipKey]
      if (-not $extractDir) {
        $extractDir = Join-Path $TempRoot ([guid]::NewGuid().ToString("N"))
        New-Item -Path $extractDir -ItemType Directory -Force | Out-Null
        # GetFullPath expands 8.3 names such as C:\Users\ADMINI~1 in %TEMP%. Compare
        # entries against the same long form, or every entry looks like it escapes.
        $extractDir = [IO.Path]::GetFullPath($extractDir)
      # Keep the dependency tree, not just the selected DWG. Validate every path
      # before writing so an archive cannot escape the temporary workspace.
      $destinations = @{}
      $totalBytes = [long]0
      foreach ($member in $zip.Entries) {
        $relative = $member.FullName -replace '/', '\'
        if ([IO.Path]::IsPathRooted($relative) -or $relative.Contains(':') -or
            @($relative.Split('\') | Where-Object { $_ -eq '..' -or $_ -match '[. ]$' }).Count -gt 0) {
          throw "Unsafe ZIP entry: $($member.FullName)"
        }
        $destination = [IO.Path]::GetFullPath((Join-Path $extractDir $relative))
        if (-not $destination.StartsWith($extractDir + '\', [StringComparison]::OrdinalIgnoreCase)) {
          throw "ZIP entry escapes staging folder: $($member.FullName)"
        }
        if (-not $member.Name) { continue }
        if ($destinations.ContainsKey($destination)) { throw "Duplicate ZIP entry: $($member.FullName)" }
        $destinations[$destination] = $true
        $totalBytes += $member.Length
        if ($totalBytes -gt 10GB -or $destinations.Count -gt 50000) { throw 'ZIP exceeds staging limits (10 GB / 50,000 files).' }
        New-Item -Path (Split-Path -Parent $destination) -ItemType Directory -Force | Out-Null
        [System.IO.Compression.ZipFileExtensions]::ExtractToFile($member, $destination, $false)
      }
        $script:xrefExtractedArchives[$zipKey] = $extractDir
      }
      $extractPath = Join-Path $extractDir ($SourceItem.EntryName -replace '/', '\')
      return [pscustomobject]@{
        SourcePath = [IO.Path]::GetFullPath($extractPath)
        SourceLabel = "Arch ZIP source"
        ProjectRoot = if ($SourceItem.ProjectRoot) { [string]$SourceItem.ProjectRoot } else { Get-ProjectRootFromArchPath -Path $SourceItem.ZipPath }
        ForceXrefsTarget = $true
        ArchiveSelectedSource = $false
        SearchRoot = $extractDir
      }
    }
    finally {
      $zip.Dispose()
    }
  }

  return [pscustomobject]@{
    SourcePath = [IO.Path]::GetFullPath([string]$SourceItem.Path)
    SourceLabel = ""
    ProjectRoot = if ($SourceItem.ProjectRoot) { [string]$SourceItem.ProjectRoot } else { "" }
    ForceXrefsTarget = $false
    ArchiveSelectedSource = $false
    SearchRoot = Split-Path -Parent ([string]$SourceItem.Path)
  }
}

function ConvertFrom-AcadStreamBytes {
  param([byte[]]$Bytes)

  if (-not $Bytes -or $Bytes.Length -eq 0) { return "" }
  # AutoCAD Core Console emits UTF-16LE (often without BOM) when stdout is redirected.
  $sampleLen = [Math]::Min($Bytes.Length, 256)
  $zeroOdd = 0
  $oddCount = 0
  for ($b = 1; $b -lt $sampleLen; $b += 2) {
    $oddCount++
    if ($Bytes[$b] -eq 0) { $zeroOdd++ }
  }
  if ($oddCount -gt 0 -and ($zeroOdd / $oddCount) -ge 0.25) {
    return [Text.Encoding]::Unicode.GetString($Bytes) -replace "`0", ''
  }
  return [Text.Encoding]::UTF8.GetString($Bytes) -replace "`0", ''
}

function Invoke-AcadCoreScript {
  param(
    [Parameter(Mandatory = $true)][string]$AcadCorePath,
    [Parameter(Mandatory = $true)][string]$DwgPath,
    [Parameter(Mandatory = $true)][string]$ScriptPath,
    [int]$TimeoutSeconds = 600,
    [hashtable]$Environment = @{}
  )

  # accoreconsole blocks forever on any unanswered prompt, which would freeze
  # the whole tool with no error surfaced, so run it through a killable process.
  Invoke-WithAcadIsolation { param($profileName, $profileDir)
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $AcadCorePath
    $psi.Arguments = ('/i "{0}" /s "{1}" /isolate {2} "{3}"' -f $DwgPath, $ScriptPath, $profileName, $profileDir)
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    foreach ($key in $Environment.Keys) { $psi.EnvironmentVariables[$key] = [string]$Environment[$key] }

    $proc = [System.Diagnostics.Process]::Start($psi)
    $stdoutMs = New-Object System.IO.MemoryStream
    $stderrMs = New-Object System.IO.MemoryStream
    $stdoutTask = $proc.StandardOutput.BaseStream.CopyToAsync($stdoutMs)
    $stderrTask = $proc.StandardError.BaseStream.CopyToAsync($stderrMs)

    $timedOut = $false
    if (-not $proc.WaitForExit($TimeoutSeconds * 1000)) {
      $timedOut = $true
      try { $proc.Kill() } catch {}
      $proc.WaitForExit()
    }
    try { [void]$stdoutTask.Wait(5000) } catch {}
    try { [void]$stderrTask.Wait(5000) } catch {}

    # Stderr is merged into the output so the Python wrapper can catch errors.
    $raw = (ConvertFrom-AcadStreamBytes $stdoutMs.ToArray()) + "`n" + (ConvertFrom-AcadStreamBytes $stderrMs.ToArray())
    $stdoutMs.Dispose()
    $stderrMs.Dispose()
    $output = @($raw -split "`r?`n" | Where-Object { $_.Length -gt 0 })
    if ($timedOut) {
      $output += "PROGRESS: ERROR: AutoCAD Core Console did not finish within $TimeoutSeconds second(s) for $([IO.Path]::GetFileName($DwgPath)) and was terminated."
    }
    $exitCode = if ($timedOut) { -1 } else { $proc.ExitCode }
    foreach ($line in $output) { Write-Host $line }
    return [pscustomobject]@{
      ExitCode = $exitCode
      Output = $output
    }
  }

}

function Invoke-AcadCoreScriptBatch {
  param(
    [Parameter(Mandatory = $true)][string]$AcadCorePath,
    [Parameter(Mandatory = $true)][object[]]$Jobs,
    [int]$MaxConcurrency = 4,
    [int]$TimeoutSeconds = 600
  )

  $jobList = @($Jobs)
  $results = @{}
  if ($jobList.Count -eq 0) { return $results }
  if ($MaxConcurrency -lt 1) { $MaxConcurrency = 1 }
  if ($jobList.Count -eq 1) {
    $job = $jobList[0]
    $envMap = if ($job.PSObject.Properties['Environment'] -and $null -ne $job.Environment) { $job.Environment } else { @{} }
    $results[$job.Key] = Invoke-AcadCoreScript -AcadCorePath $AcadCorePath -DwgPath $job.DwgPath -ScriptPath $job.ScriptPath -TimeoutSeconds $TimeoutSeconds -Environment $envMap
    return $results
  }

  $active = New-Object 'System.Collections.Generic.List[object]'
  $nextIndex = 0

  try {
    while ($nextIndex -lt $jobList.Count -or $active.Count -gt 0) {
      while ($nextIndex -lt $jobList.Count -and $active.Count -lt $MaxConcurrency) {
        $job = $jobList[$nextIndex]
        $nextIndex++
        $isolation = New-AcadIsolationProfile
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $AcadCorePath
        $psi.Arguments = ('/i "{0}" /s "{1}" /isolate {2} "{3}"' -f $job.DwgPath, $job.ScriptPath, $isolation.Name, $isolation.Folder)
        $psi.UseShellExecute = $false
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.CreateNoWindow = $true
        if ($job.PSObject.Properties['Environment'] -and $null -ne $job.Environment) {
          foreach ($key in $job.Environment.Keys) { $psi.EnvironmentVariables[$key] = [string]$job.Environment[$key] }
        }
        $proc = [System.Diagnostics.Process]::Start($psi)
        $stdoutMs = New-Object System.IO.MemoryStream
        $stderrMs = New-Object System.IO.MemoryStream
        $active.Add([pscustomobject]@{
          Job        = $job
          Proc       = $proc
          StdoutMs   = $stdoutMs
          StderrMs   = $stderrMs
          StdoutTask = $proc.StandardOutput.BaseStream.CopyToAsync($stdoutMs)
          StderrTask = $proc.StandardError.BaseStream.CopyToAsync($stderrMs)
          StartedAt  = [DateTime]::UtcNow
          Isolation  = $isolation.Folder
        })
      }

      Start-Sleep -Milliseconds 120
      for ($idx = $active.Count - 1; $idx -ge 0; $idx--) {
        $slot = $active[$idx]
        $elapsed = ([DateTime]::UtcNow - $slot.StartedAt).TotalSeconds
        $timedOut = $false
        if (-not $slot.Proc.HasExited) {
          if ($elapsed -ge $TimeoutSeconds) {
            $timedOut = $true
            try { $slot.Proc.Kill() } catch {}
            try { $slot.Proc.WaitForExit() } catch {}
          }
          else {
            continue
          }
        }
        else {
          try { $slot.Proc.WaitForExit() } catch {}
        }

        try { [void]$slot.StdoutTask.Wait(5000) } catch {}
        try { [void]$slot.StderrTask.Wait(5000) } catch {}
        $raw = (ConvertFrom-AcadStreamBytes $slot.StdoutMs.ToArray()) + "`n" + (ConvertFrom-AcadStreamBytes $slot.StderrMs.ToArray())
        $slot.StdoutMs.Dispose()
        $slot.StderrMs.Dispose()
        $output = @($raw -split "`r?`n" | Where-Object { $_.Length -gt 0 })
        if ($timedOut) {
          $output += "PROGRESS: ERROR: AutoCAD Core Console did not finish within $TimeoutSeconds second(s) for $([IO.Path]::GetFileName($slot.Job.DwgPath)) and was terminated."
        }
        $exitCode = if ($timedOut) { -1 } else { $slot.Proc.ExitCode }
        foreach ($line in $output) { Write-Host $line }
        $results[$slot.Job.Key] = [pscustomobject]@{
          ExitCode = $exitCode
          Output   = $output
        }
        try { $slot.Proc.Dispose() } catch {}
        Remove-AcadIsolationProfile -Folder $slot.Isolation
        $active.RemoveAt($idx)
      }
    }
  }
  finally {
    # Stopped early: end the AutoCAD processes still running and drop their profiles.
    foreach ($slot in @($active | ForEach-Object { $_ })) {
      try { if (-not $slot.Proc.HasExited) { $slot.Proc.Kill(); $slot.Proc.WaitForExit() } } catch {}
      try { $slot.StdoutMs.Dispose() } catch {}
      try { $slot.StderrMs.Dispose() } catch {}
      try { $slot.Proc.Dispose() } catch {}
      Remove-AcadIsolationProfile -Folder $slot.Isolation
    }
  }

  return $results
}

function Get-AuditErrorCount {
  param([string[]]$OutputLines)

  # Sum all AUDIT summary counts in the output (returns $null if none seen) so an
  # earlier auto-recovery audit on open cannot be masked by a subsequent 0-error AUDIT.
  $count = $null
  foreach ($line in @($OutputLines)) {
    $match = [regex]::Match($line, '(?i)Total errors found(?: during audit)?\s+(\d+)')
    if ($match.Success) {
      $value = [int]$match.Groups[1].Value
      $count = if ($null -eq $count) { $value } else { $count + $value }
    }
  }
  return $count
}

function Get-AcadRecoverySignal {
  param([string[]]$OutputLines)

  # Core Console silently salvages damaged drawings on open and discards corrupt
  # objects before verify_AUDIT.scr runs _.AUDIT N. Detect any recovery signal so
  # a file requiring RECOVER in AutoCAD can never pass reopen verification.
  $patterns = @(
    'Salvaged database from drawing',
    'Drawing recovery\.',
    'Object discarded',
    'Error\s+\d+\s*\(e[A-Za-z0-9]+\)',
    'Invalid objects\s+[1-9]\d*'
  )
  foreach ($line in @($OutputLines)) {
    foreach ($pattern in $patterns) {
      if ($line -match $pattern) { return $line.Trim() }
    }
  }
  return $null
}

function Get-AcadOutputFailureSignal {
  param([string[]]$OutputLines)

  # A zero exit code from accoreconsole does not guarantee every command ran;
  # scan the output for signals that NETLOAD/STRIPREFPATHS or another step failed.
  $patterns = @(
    'Unknown command',
    'Unable to load',
    'Cannot load assembly',
    'FATAL ERROR',
    'INTERNAL ERROR'
  )
  foreach ($line in @($OutputLines)) {
    foreach ($pattern in $patterns) {
      if ($line -match [regex]::Escape($pattern)) { return $line.Trim() }
    }
  }
  return $null
}

Write-Host "PROGRESS: Staging cleanup commands..."
$sourceTempRoot = Join-Path $env:TEMP ("acies-clean-xrefs-sources-" + [guid]::NewGuid().ToString("N"))
$script:xrefExtractedArchives = @{}
New-Item -Path $sourceTempRoot -ItemType Directory -Force | Out-Null

# Stage run-scoped AutoLISP & .scr files inside $sourceTempRoot so concurrent runs
# never overwrite each other's settings and temp scripts are always cleaned up.
$lisp = Join-Path $sourceTempRoot "cleanup_tmp.lsp"
$setByLayerBlock = ""
if ($SetByLayer) {
  $setByLayerBlock = @'
  ;; Use SETBYLAYER on everything in the current space, then answer "Yes" to
  ;; each prompt it actually asks ("Change ByBlock to ByLayer?", "Include
  ;; blocks?"). It skips prompts that do not apply and asks none when nothing
  ;; is selectable (empty modelspace); fixed answers would then run as
  ;; "Unknown command" and fail the drawing. CMDACTIVE bit 1 is the command
  ;; itself (script and AutoLISP set other bits).
  (command "_.-SETBYLAYER" "All" "")
  (setq i 0)
  (while (and (= 1 (logand 1 (getvar "CMDACTIVE"))) (< i 4))
    (command "_Y")
    (setq i (1+ i))
  )

'@
}

$hatchBlock = ""
if ($HatchColor) {
  $hatchBlock = @'
  ;; Change color of non-nested modelspace hatches to 9 (excluding WALL layers)
  ;; This runs AFTER SETBYLAYER so the color override is preserved
  ;; ssget "X" with filter: HATCH entities in modelspace (410 = "Model")
  ;; Recolor through CHPROP rather than entmod: hand-edited HATCH entity
  ;; lists can leave malformed data that trips AUDIT/recovery on reopen.
  (setq ss (ssget "_X" '((0 . "HATCH") (410 . "Model"))))
  (if ss
    (progn
      (setq target (ssadd))
      (setq i 0)
      (repeat (sslength ss)
        (setq ent (ssname ss i))
        (setq layerName (cdr (assoc 8 (entget ent))))
        ;; Check if layer name does NOT contain "WALL" (case-insensitive)
        (if (not (wcmatch (strcase layerName) "*WALL*"))
          (ssadd ent target)
        )
        (setq i (1+ i))
      )
      (if (> (sslength target) 0)
        (command "_.CHPROP" target "" "_Color" "9" "")
      )
    )
  )

'@
}

$purgeBlock = ""
if ($Purge) {
  $purgeBlock = @'
  ;; Purge the entire drawing; "All", "*" (everything), "No" to confirm each
  (command "_.-PURGE" "All" "*" "N")

'@
}

$auditBlock = ""
if ($Audit) {
  $auditBlock = @'
  ;; Audit the drawing; "Yes" to fix errors
  (command "_.AUDIT" "Y")

'@
}

$lispContent = @"
(defun c:CLEANUP (/ oldCMDECHO oldTab ss target i ent layerName)
  ;; Remember current command echo setting, then turn it off:
  (setq oldCMDECHO (getvar "CMDECHO")
        oldTab     (getvar "CTAB"))
  (setvar "CMDECHO" 0)

  ;; Ensure commands run from Model space (setvar avoids layout-switch
  ;; command quirks in accoreconsole)
  (if (/= oldTab "Model")
    (setvar "CTAB" "Model")
  )

$setByLayerBlock$hatchBlock$purgeBlock$auditBlock
  ;; Restore layout/model state if it changed
  (if (/= oldTab (getvar "CTAB"))
    (setvar "CTAB" oldTab)
  )

  ;; Restore command echo setting
  (setvar "CMDECHO" oldCMDECHO)
  (princ)
)
"@
[IO.File]::WriteAllText($lisp, $lispContent, [Text.Encoding]::Default)

# Make .scr that runs the requested steps
$script = Join-Path $sourceTempRoot "run_STRIP.scr"
$lispPathForScript = ($lisp -replace '\\', '/')
# Core Console shows no dialogs, so profile-backed FILEDIA/CMDDIA are left alone.
# Both tool files load first, so SECURELOAD is the user's again before any drawing work.
$runCleanup = $SetByLayer -or $Purge -or $Audit -or $HatchColor
$runSanitizeOle = $hasPrepareXrefsDll
$runMatchLayerState = $MatchLayerState -and $hasPrepareXrefsDll
$loadLines = @()
if ($StripXrefs -or $runSanitizeOle -or $runMatchLayerState) { $loadLines += @("_.NETLOAD", "`"$dll`"") }
if ($runCleanup) { $loadLines += "(load `"$lispPathForScript`")" }
$scriptLines = @("CMDECHO 1")
if ($loadLines.Count -gt 0) { $scriptLines += Get-AcadTrustedLoadScriptLines -LoadLines $loadLines }
if ($runSanitizeOle) { $scriptLines += "PURGEDEGENERATEOLE" }
if ($StripXrefs) { $scriptLines += "STRIPREFPATHS" }
if ($runCleanup) { $scriptLines += "CLEANUP" }
if ($runMatchLayerState) { $scriptLines += "MATCHLAYERSTATE" }

$scriptLines += "_.QSAVE"
$scriptLines += "_.QUIT"
$scriptLines += "_Y"
$scriptContent = ($scriptLines -join "`r`n") + "`r`n"
[IO.File]::WriteAllText($script, $scriptContent, [Text.Encoding]::Default)

# Audit-only script used to verify each processed drawing reopens cleanly.
# "N" answers "Fix any errors detected?" so verification never mutates the file.
# Reopening alone can mark the database modified (xref re-resolution, regen),
# so QUIT must be followed by "_Y" to answer the "Really want to discard all
# changes?" prompt; without it accoreconsole waits on that prompt forever.
$verifyScript = Join-Path $sourceTempRoot "verify_AUDIT.scr"
$verifyContent = (@(
  "CMDECHO 1",
  "_.AUDIT",
  "N",
  "_.QUIT",
  "_Y"
) -join "`r`n") + "`r`n"
[IO.File]::WriteAllText($verifyScript, $verifyContent, [Text.Encoding]::Default)

# Resolve files: prefer workflow source manifest, then preselected list, otherwise open the DWG picker.
$sourceItems = @()
if (-not [string]::IsNullOrWhiteSpace($SourceManifestPath) -and (Test-Path -LiteralPath $SourceManifestPath)) {
  $sourceItems = @(Read-SourceManifest -ManifestPath $SourceManifestPath)
  if ($sourceItems.Count -gt 0) {
    Write-Host "PROGRESS: Using $($sourceItems.Count) selected DWG source(s)."
  }
  else {
    Write-Host "PROGRESS: Provided source manifest was empty. Opening DWG file picker..."
  }
}
elseif (-not [string]::IsNullOrWhiteSpace($SourceManifestPath)) {
  Write-Host "PROGRESS: Provided source manifest path not found. Opening DWG file picker..."
}

if (($sourceItems.Count -eq 0) -and -not [string]::IsNullOrWhiteSpace($FilesListPath) -and (Test-Path -LiteralPath $FilesListPath)) {
  $filesFromList = @(
    Get-Content -LiteralPath $FilesListPath -Encoding UTF8 |
      Where-Object {
        $_ -and
        $_.Trim() -and
        (Test-Path -LiteralPath $_.Trim()) -and
        ([IO.Path]::GetExtension($_.Trim()) -ieq ".dwg")
      } |
      ForEach-Object { [IO.Path]::GetFullPath($_.Trim()) } |
      Select-Object -Unique
  )
  $sourceItems = @($filesFromList | ForEach-Object { New-FileSourceItem -Path $_ })
  if ($sourceItems.Count -gt 0) {
    Write-Host "PROGRESS: Using $($sourceItems.Count) DWG file(s) from auto-selected project folder."
  }
  else {
    Write-Host "PROGRESS: Provided files list was empty. Opening DWG file picker..."
  }
}
elseif (($sourceItems.Count -eq 0) -and -not [string]::IsNullOrWhiteSpace($FilesListPath)) {
  Write-Host "PROGRESS: Provided files list path not found. Opening DWG file picker..."
}

if ($sourceItems.Count -eq 0) {
  $sourceItems = @(Select-SourceItemsWithDialog -InitialDirectory $DefaultDirectory)
}

if ($sourceItems.Count -eq 0) {
  Write-Host "PROGRESS: CANCELLED: No DWG files selected."
  exit 2
}

$files = @($sourceItems | ForEach-Object { Get-SourceItemDisplayPath -SourceItem $_ })
$inputFolder = ""
if ($sourceItems.Count -gt 0) {
  $firstItem = $sourceItems[0]
  if ($firstItem.Kind -eq "zipEntry") {
    $inputFolder = Split-Path -Path ([string]$firstItem.ZipPath) -Parent
  }
  else {
    $inputFolder = Split-Path -Path ([string]$firstItem.Path) -Parent
  }
}
if (-not [string]::IsNullOrWhiteSpace($inputFolder)) {
  Write-Host "PROGRESS: INPUT_FOLDER: $inputFolder"
}
Write-Host "PROGRESS: Processing $($sourceItems.Count) file(s)..."

$disciplineShort = Get-DisciplineShort $DisciplineShort
$failed = @()
$failedReasons = New-Object 'System.Collections.Generic.List[string]'
$processed = @()
$comparisonPairs = @()
$i = 0
$outputFolder = ""
try {
  # Phase 1: Resolve all sources and stage disposable copies for parallel PrepareXrefs.
  $resolvedItems = New-Object 'System.Collections.Generic.List[object]'
  $prepareJobs = New-Object 'System.Collections.Generic.List[object]'
  $seenTargets = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)

  foreach ($sourceItem in $sourceItems) {
    $i++
    $displayPath = Get-SourceItemDisplayPath -SourceItem $sourceItem
    $name = if ($sourceItem.Kind -eq "zipEntry") { [IO.Path]::GetFileName([string]$sourceItem.EntryName) } else { [IO.Path]::GetFileName([string]$sourceItem.Path) }
    Write-Host "PROGRESS: Preparing $i of $($sourceItems.Count): $name"

    try {
      $resolvedSource = Resolve-SourceItemToWorkingSource -SourceItem $sourceItem -TempRoot $sourceTempRoot
      $fullPath = [IO.Path]::GetFullPath([string]$resolvedSource.SourcePath)
      $parts = $fullPath -split '[\\/]'

      $sourcePath = $fullPath
      $workingPath = $fullPath
      $targetDir = Split-Path -Parent $fullPath
      $stagedInXrefs = $false
      $archiveSelectedSource = [bool]$resolvedSource.ArchiveSelectedSource
      $stageLabel = [string]$resolvedSource.SourceLabel

      $explicitTargetDir = if ($sourceItem.PSObject.Properties['TargetDir']) { [string]$sourceItem.TargetDir } else { "" }
      $explicitTargetName = if ($sourceItem.PSObject.Properties['TargetName']) { [string]$sourceItem.TargetName } else { "" }

      if (-not [string]::IsNullOrWhiteSpace($explicitTargetDir)) {
        $targetDir = [IO.Path]::GetFullPath($explicitTargetDir)
        if (-not (Test-Path -LiteralPath $targetDir)) {
          New-Item -Path $targetDir -ItemType Directory -Force | Out-Null
          Write-Host "PROGRESS: Created Xrefs folder at $targetDir"
        }
        $stagedInXrefs = $true
        if ([string]::IsNullOrWhiteSpace($stageLabel)) {
          $stageLabel = if ($sourceItem.Kind -eq "zipEntry") { "Arch ZIP source" } else { "Arch source" }
        }
        Write-Host "PROGRESS: Preparing $stageLabel for Xrefs transfer: $name"
      }
      elseif ($resolvedSource.ForceXrefsTarget) {
        $projectRoot = [string]$resolvedSource.ProjectRoot
        if ([string]::IsNullOrWhiteSpace($projectRoot)) {
          throw "Project root is required for ZIP XREF source: $displayPath"
        }
        $targetDir = Join-Path -Path $projectRoot -ChildPath "Xrefs"
        if (-not (Test-Path -LiteralPath $targetDir)) {
          New-Item -Path $targetDir -ItemType Directory -Force | Out-Null
          Write-Host "PROGRESS: Created Xrefs folder at $targetDir"
        }
        $stagedInXrefs = $true
        if ([string]::IsNullOrWhiteSpace($stageLabel)) { $stageLabel = "Arch source" }
        Write-Host "PROGRESS: Preparing Arch ZIP source for Xrefs transfer: $name"
      }
      else {
        $xrefIndex = Find-FolderIndex $parts 'Xrefs'
        if ($xrefIndex -lt 0) { $xrefIndex = Find-FolderIndex $parts 'Xref' }
        $archIndex = Find-FolderIndex $parts 'Arch'

        if ($xrefIndex -ge 0) {
          $relativeXrefParts = @()
          if (($xrefIndex + 1) -le ($parts.Count - 2)) {
            $relativeXrefParts = @($parts[($xrefIndex + 1)..($parts.Count - 2)])
          }
          if (@($relativeXrefParts | Where-Object { $_ -ieq 'Archive' }).Count -gt 0) {
            throw "Selected DWG is already inside the Xrefs\Archive folder. Choose a DWG from Arch or the active Xrefs folder instead."
          }

          $targetDir = Join-PathParts $parts[0..$xrefIndex]
          $stagedInXrefs = $true
          $archiveSelectedSource = $true
          $stageLabel = "Xrefs source"
          Write-Host "PROGRESS: Preparing Xrefs source for Xrefs cleanup: $name"
        }
        elseif ($archIndex -ge 0) {
          if ($archIndex -le 0) {
            $projectRoot = $parts[0]
          }
          else {
            $projectRoot = Join-PathParts $parts[0..($archIndex - 1)]
          }
          $targetDir = Join-Path -Path $projectRoot -ChildPath "Xrefs"
          if (-not (Test-Path -LiteralPath $targetDir)) {
            New-Item -Path $targetDir -ItemType Directory -Force | Out-Null
            Write-Host "PROGRESS: Created Xrefs folder at $targetDir"
          }
          $stagedInXrefs = $true
          $stageLabel = "Arch source"
          Write-Host "PROGRESS: Preparing Arch source for Xrefs transfer: $name"
        }
      }

      if (-not [string]::IsNullOrWhiteSpace($explicitTargetName)) {
        $rawTarget = $explicitTargetName.Trim()
        if ($rawTarget.EndsWith('.dwg', [StringComparison]::OrdinalIgnoreCase)) {
          $rawTarget = $rawTarget.Substring(0, $rawTarget.Length - 4)
        }
        $targetName = Get-CleanFileName $rawTarget
        $targetBase = $targetName
      }
      else {
        $baseName = [IO.Path]::GetFileNameWithoutExtension($sourcePath)
        $sheetId = Get-SheetIdFromName $baseName
        if ($sheetId) {
          $targetBase = Get-CleanFileName $sheetId
        }
        else {
          $targetBase = Get-CleanFileName $baseName
        }
        $targetName = "{0} ({1})" -f $targetBase, $disciplineShort
      }
      $targetPath = Join-Path -Path $targetDir -ChildPath "$targetName.dwg"
      if ($sourceItem.AddOnly -and (-not $stagedInXrefs -or $archiveSelectedSource -or (Test-Path -LiteralPath $targetPath))) {
        throw "Cannot add '$targetName.dwg'. Choose an unused name in Xrefs."
      }
      $normalizedTargetKey = [IO.Path]::GetFullPath($targetPath)
      if (-not $seenTargets.Add($normalizedTargetKey)) {
        throw "Duplicate output filename '$targetName.dwg' in $targetDir. Rename or remove the duplicate selection."
      }

      $itemKey = "item_$i"
      $prepareOutput = ""
      if ($BindExplode -and -not $SkipAcad) {
        $framework = if ([Diagnostics.FileVersionInfo]::GetVersionInfo($acadCore).FileMajorPart -ge 25) { 'net8.0-windows' } else { 'net48' }
        $prepareDll = Join-Path $scriptRoot "PrepareXrefs-bin\$framework\PrepareXrefs.dll"
        if (-not (Test-Path -LiteralPath $prepareDll)) { throw "Missing XREF preparation component: $prepareDll" }
        $prepareDir = Join-Path $sourceTempRoot ([guid]::NewGuid().ToString('N'))
        New-Item -Path $prepareDir -ItemType Directory -Force | Out-Null
        $prepareInput = Join-Path $prepareDir 'input.dwg'
        $prepareOutput = Join-Path $prepareDir 'prepared.dwg'
        Copy-Item -LiteralPath $sourcePath -Destination $prepareInput
        $prepareScript = Join-Path $prepareDir 'prepare.scr'
        # Write without a UTF-8 BOM: AutoCAD Core Console treats a leading BOM as part of
        # line 1, causing (setq aciesSavedSecureLoad ...) to fail and leaving SECURELOAD at 0.
        $prepareLines = @(Get-AcadTrustedLoadScriptLines -LoadLines @('_.NETLOAD', ('"' + $prepareDll + '"'))) +
          @('ACIESPREPAREXREFS', '_.QUIT', '_Y')
        [IO.File]::WriteAllText($prepareScript, ($prepareLines -join "`r`n") + "`r`n", [Text.Encoding]::Default)
        $prepareJobs.Add([pscustomobject]@{
          Key         = $itemKey
          DwgPath     = $prepareInput
          ScriptPath  = $prepareScript
          Environment = @{
            ACIES_XREF_SOURCE      = $sourcePath
            ACIES_XREF_OUTPUT      = $prepareOutput
            ACIES_XREF_SEARCH_ROOT = $resolvedSource.SearchRoot
            ACIES_XREF_PACKAGE     = if ($sourceItem.Kind -eq 'zipEntry') { '1' } else { '0' }
          }
        })
      }

      $resolvedItems.Add([pscustomobject]@{
        Key                   = $itemKey
        Index                 = $i
        DisplayPath           = $displayPath
        Name                  = $name
        SourcePath            = $sourcePath
        WorkingPath           = $workingPath
        TargetDir             = $targetDir
        AddOnly               = $sourceItem.AddOnly
        TargetName            = $targetName
        TargetBase            = $targetBase
        TargetPath            = $targetPath
        StagedInXrefs         = $stagedInXrefs
        ArchiveSelectedSource = $archiveSelectedSource
        StageLabel            = $stageLabel
        PrepareOutput         = $prepareOutput
      })
    }
    catch {
      $reason = "Failed to prepare $name - $_"
      Write-Host "PROGRESS: ERROR: $reason"
      $failed += $displayPath
      $failedReasons.Add($reason)
    }
  }

  # Phase 1b: Run PrepareXrefs across up to 4 concurrent Core Console workers.
  $prepareResults = @{}
  if ($prepareJobs.Count -gt 0) {
    Write-Host "PROGRESS: Binding and exploding modelspace Xrefs in $($prepareJobs.Count) drawing(s)..."
    $prepareResults = Invoke-AcadCoreScriptBatch -AcadCorePath $acadCore -Jobs @($prepareJobs | ForEach-Object { $_ }) -MaxConcurrency 4
  }

  if ($SkipAcad) {
    # SkipAcad mode (unit tests): archive & promote directly without AutoCAD processing.
    foreach ($entry in @($resolvedItems | ForEach-Object { $_ })) {
      $stagedIncomingPath = ""
      $archivedSelectedSourcePath = ""
      $comparisonOldPath = ""
      try {
        $workingPath = $entry.SourcePath
        if ($entry.StagedInXrefs) {
          $workingPath = New-IncomingWorkingCopy -SourcePath $entry.SourcePath -TargetDir $entry.TargetDir -SourceLabel $entry.StageLabel
          $stagedIncomingPath = $workingPath
          if ($entry.ArchiveSelectedSource) {
            $archivedSelectedSourcePath = Move-FileToArchive -FilePath $entry.SourcePath -ArchiveRoot $entry.TargetDir -Message "Archived selected Xrefs source to"
            if ([string]::Equals(
                [IO.Path]::GetFullPath($entry.SourcePath),
                [IO.Path]::GetFullPath($entry.TargetPath),
                [StringComparison]::OrdinalIgnoreCase
              )) {
              $comparisonOldPath = $archivedSelectedSourcePath
            }
          }
          Write-Host "PROGRESS: Final target in Xrefs: $([IO.Path]::GetFileName($entry.TargetPath))"
        }

        $existing = if (-not $entry.AddOnly) {
          Get-ChildItem -LiteralPath $entry.TargetDir -File |
            Where-Object { $_.Extension -ieq ".dwg" -and $_.BaseName -ieq $entry.TargetName }
        }
        Write-Host "PROGRESS: Checking exact target-name collisions for '$($entry.TargetName)' in $($entry.TargetDir)"
        foreach ($item in $existing) {
          if ($item.FullName -ne $workingPath) {
            $archivedCollisionPath = Move-FileToArchive -FilePath $item.FullName -ArchiveRoot $entry.TargetDir -Message "Archived existing file to"
            if ($item.Extension -ieq ".dwg") {
              $comparisonOldPath = $archivedCollisionPath
            }
          }
        }

        if ($workingPath -ne $entry.TargetPath) {
          if ($entry.AddOnly) {
            # Fail without overwriting if a file appeared after review.
            [IO.File]::Move($workingPath, $entry.TargetPath)
          } else {
            Move-Item -LiteralPath $workingPath -Destination $entry.TargetPath -Force
          }
          $workingPath = $entry.TargetPath
          $stagedIncomingPath = ""
        }
        if ([string]::IsNullOrWhiteSpace($outputFolder)) {
          $outputFolder = Split-Path -Parent ([IO.Path]::GetFullPath($workingPath))
        }
        if (
          -not [string]::IsNullOrWhiteSpace($comparisonOldPath) -and
          (Test-Path -LiteralPath $comparisonOldPath -PathType Leaf) -and
          (Test-Path -LiteralPath $workingPath -PathType Leaf)
        ) {
          $comparisonPairs += [pscustomobject]@{
            NewPath = [IO.Path]::GetFullPath($workingPath)
            OldPath = [IO.Path]::GetFullPath($comparisonOldPath)
            Label   = $entry.TargetBase
          }
        }
        $i = $entry.Index
        Write-Host "PROGRESS: Processing $i of $($sourceItems.Count): $([IO.Path]::GetFileName($workingPath))"
        Write-Host "PROGRESS: SkipAcad enabled. Skipping accoreconsole execution for $([IO.Path]::GetFileName($workingPath))."
        $processed += $workingPath
      }
      catch {
        if (-not [string]::IsNullOrWhiteSpace($stagedIncomingPath) -and (Test-Path -LiteralPath $stagedIncomingPath -PathType Leaf)) {
          Remove-Item -LiteralPath $stagedIncomingPath -Force -ErrorAction SilentlyContinue
        }
        if (-not [string]::IsNullOrWhiteSpace($archivedSelectedSourcePath) -and
            (Test-Path -LiteralPath $archivedSelectedSourcePath -PathType Leaf) -and
            -not (Test-Path -LiteralPath $entry.SourcePath -PathType Leaf)) {
          Move-Item -LiteralPath $archivedSelectedSourcePath -Destination $entry.SourcePath -ErrorAction SilentlyContinue
        }
        $reason = "Failed to prepare $($entry.Name) - $_"
        Write-Host "PROGRESS: ERROR: $reason"
        $failed += $entry.DisplayPath
        $failedReasons.Add($reason)
      }
    }
  }
  else {
    # Phase 2: Validate PrepareXrefs results and copy to temp staging files.
    # Live Xrefs/ files are NOT archived or replaced until cleanup AND reopen AUDIT pass.
    $cleanQueue = New-Object 'System.Collections.Generic.List[object]'
    foreach ($entry in @($resolvedItems | ForEach-Object { $_ })) {
      try {
        $transferSource = $entry.SourcePath
        $keptSources = @()
        if ($BindExplode) {
          $prepareRun = $prepareResults[$entry.Key]
          if ($null -eq $prepareRun -or $prepareRun.ExitCode -ne 0 -or
              -not (Test-Path -LiteralPath ($entry.PrepareOutput + '.ready')) -or
              -not (Test-Path -LiteralPath $entry.PrepareOutput)) {
            $prepErr = ""
            if ($null -ne $prepareRun) {
              $errLine = @($prepareRun.Output) | Where-Object { $_ -match '^PROGRESS:\s*ERROR:\s*(.+)$' } | Select-Object -Last 1
              if ($errLine) { $prepErr = ([string]$errLine -replace '^PROGRESS:\s*ERROR:\s*', '').Trim() }
            }
            if ($prepErr) {
              throw "Binding/exploding failed ($prepErr). Existing Xrefs and source drawings have been preserved."
            }
            throw 'Binding/exploding failed. Existing Xrefs and source drawings have been preserved. See AutoCAD output above.'
          }
          $transferSource = $entry.PrepareOutput
          foreach ($line in @($prepareRun.Output)) {
            $keptMatch = [regex]::Match([string]$line, '^ACIES_XREF_KEPT:\s*(.+?)\s*$')
            if ($keptMatch.Success) { $keptSources += $keptMatch.Groups[1].Value }
          }
        }

        $stageDir = Join-Path $sourceTempRoot ("stage-" + [guid]::NewGuid().ToString('N'))
        New-Item -Path $stageDir -ItemType Directory -Force | Out-Null
        $stagedCleanPath = Join-Path -Path $stageDir -ChildPath ([IO.Path]::GetFileName($entry.TargetPath))
        Copy-Item -LiteralPath $transferSource -Destination $stagedCleanPath -Force

        $cleanQueue.Add([pscustomobject]@{
          Key         = $entry.Key
          Entry       = $entry
          StagedPath  = $stagedCleanPath
          KeptSources = $keptSources
        })
      }
      catch {
        $reason = "Failed to prepare $($entry.Name) - $_"
        Write-Host "PROGRESS: ERROR: $reason"
        $failed += $entry.DisplayPath
        $failedReasons.Add($reason)
      }
    }

    # Phase 3: Run main cleanup (PURGEDEGENERATEOLE, StripRefPaths, SetByLayer, HatchColor, Purge, Audit) on temp copies.
    $verifiedQueue = New-Object 'System.Collections.Generic.List[object]'
    if ($cleanQueue.Count -gt 0) {
      $cleanJobs = @($cleanQueue | ForEach-Object {
        $jobEnv = @{}
        if ($runMatchLayerState) {
          $existingTarget = $_.Entry.TargetPath
          if (-not [string]::IsNullOrWhiteSpace($existingTarget) -and (Test-Path -LiteralPath $existingTarget -PathType Leaf)) {
            $jobEnv['ACIES_EXISTING_XREF_PATH'] = [IO.Path]::GetFullPath($existingTarget)
          }
        }
        [pscustomobject]@{
          Key         = $_.Key
          DwgPath     = $_.StagedPath
          ScriptPath  = $script
          Environment = $jobEnv
        }
      })
      $cleanResults = Invoke-AcadCoreScriptBatch -AcadCorePath $acadCore -Jobs $cleanJobs -MaxConcurrency 4
      foreach ($item in @($cleanQueue | ForEach-Object { $_ })) {
        $acadRun = $cleanResults[$item.Key]
        $workingName = [IO.Path]::GetFileName($item.Entry.TargetPath)
        $auditErrors = Get-AuditErrorCount -OutputLines $acadRun.Output
        if ($null -ne $auditErrors -and $auditErrors -gt 0) {
          Write-Host "PROGRESS: WARNING: AUDIT found and fixed $auditErrors error(s) in $workingName."
        }
        $failureSignal = Get-AcadOutputFailureSignal -OutputLines $acadRun.Output
        if ($acadRun.ExitCode -ne 0) {
          Write-AcadOutputTail -Label $workingName -Lines $acadRun.Output
          $reason = "AutoCAD Core Console exited with code $($acadRun.ExitCode) for $workingName. Existing Xrefs were preserved."
          Write-Host "PROGRESS: ERROR: $reason"
          $failed += $item.Entry.DisplayPath
          $failedReasons.Add($reason)
        }
        elseif ($failureSignal) {
          Write-AcadOutputTail -Label $workingName -Lines $acadRun.Output
          $reason = "AutoCAD reported a problem while processing $workingName - $failureSignal. Existing Xrefs were preserved."
          Write-Host "PROGRESS: ERROR: $reason"
          $failed += $item.Entry.DisplayPath
          $failedReasons.Add($reason)
        }
        else {
          $verifiedQueue.Add($item)
        }
      }
    }

    # Phase 4: Reopen each cleaned temp copy and run a read-only AUDIT before touching Xrefs/.
    $promoteQueue = New-Object 'System.Collections.Generic.List[object]'
    if ($verifiedQueue.Count -gt 0) {
      Write-Host "PROGRESS: Verifying $($verifiedQueue.Count) drawing(s) reopen cleanly..."
      $verifyJobs = @()
      for ($vi = 0; $vi -lt $verifiedQueue.Count; $vi++) {
        $verifyJobs += [pscustomobject]@{
          Key        = "verify_$vi"
          DwgPath    = $verifiedQueue[$vi].StagedPath
          ScriptPath = $verifyScript
        }
      }
      $verifyResults = Invoke-AcadCoreScriptBatch -AcadCorePath $acadCore -Jobs $verifyJobs -MaxConcurrency 4
      for ($vi = 0; $vi -lt $verifiedQueue.Count; $vi++) {
        $item = $verifiedQueue[$vi]
        $name = [IO.Path]::GetFileName($item.Entry.TargetPath)
        $verifyRun = $verifyResults["verify_$vi"]
        $recoverySignal = Get-AcadRecoverySignal -OutputLines $verifyRun.Output
        $verifyErrors = Get-AuditErrorCount -OutputLines $verifyRun.Output
        if ($verifyRun.ExitCode -ne 0) {
          Write-AcadOutputTail -Label $name -Lines $verifyRun.Output
          $reason = "$name failed to reopen for verification (exit code $($verifyRun.ExitCode)). Existing Xrefs were preserved."
          Write-Host "PROGRESS: ERROR: $reason"
          $failed += $item.Entry.DisplayPath
          $failedReasons.Add($reason)
        }
        elseif ($recoverySignal) {
          Write-AcadOutputTail -Label $name -Lines $verifyRun.Output
          $reason = "$name required drawing recovery on reopen ($recoverySignal). Existing Xrefs were preserved."
          Write-Host "PROGRESS: ERROR: $reason"
          $failed += $item.Entry.DisplayPath
          $failedReasons.Add($reason)
        }
        elseif ($null -eq $verifyErrors) {
          Write-AcadOutputTail -Label $name -Lines $verifyRun.Output
          $reason = "Could not read AUDIT results while verifying $name. Existing Xrefs were preserved."
          Write-Host "PROGRESS: ERROR: $reason"
          $failed += $item.Entry.DisplayPath
          $failedReasons.Add($reason)
        }
        elseif ($verifyErrors -gt 0) {
          Write-AcadOutputTail -Label $name -Lines $verifyRun.Output
          $reason = "$name still reports $verifyErrors AUDIT error(s) on reopen. Existing Xrefs were preserved."
          Write-Host "PROGRESS: ERROR: $reason"
          $failed += $item.Entry.DisplayPath
          $failedReasons.Add($reason)
        }
        else {
          Write-Host "PROGRESS: Verified clean on reopen: $name"
          $promoteQueue.Add($item)
        }
      }
    }

    # Phase 5: Only verified drawings archive & replace existing Xrefs/ files (with rollback on error).
    foreach ($item in @($promoteQueue | ForEach-Object { $_ })) {
      $entry = $item.Entry
      $stagedIncomingPath = ""
      $archivedSelectedSourcePath = ""
      $archivedCollisionPaths = New-Object 'System.Collections.Generic.List[object]'
      $comparisonOldPath = ""
      try {
        foreach ($keptSource in @($item.KeptSources)) {
          $keptTarget = Join-Path -Path $entry.TargetDir -ChildPath ([IO.Path]::GetFileName($keptSource))
          if ((Test-Path -LiteralPath $keptSource -PathType Leaf) -and -not (Test-Path -LiteralPath $keptTarget)) {
            Copy-Item -LiteralPath $keptSource -Destination $keptTarget
            Write-Host "PROGRESS: Copied attached XREF to Xrefs: $([IO.Path]::GetFileName($keptSource))"
          }
        }

        $workingPath = $item.StagedPath
        if ($entry.StagedInXrefs -or ($item.StagedPath -ne $entry.SourcePath)) {
          $label = if ($entry.StageLabel) { $entry.StageLabel } else { 'prepared source' }
          $workingPath = New-IncomingWorkingCopy -SourcePath $item.StagedPath -TargetDir $entry.TargetDir -SourceLabel $label
          $stagedIncomingPath = $workingPath
        }
        if ($entry.StagedInXrefs) {
          if ($entry.ArchiveSelectedSource) {
            $archivedSelectedSourcePath = Move-FileToArchive -FilePath $entry.SourcePath -ArchiveRoot $entry.TargetDir -Message "Archived selected Xrefs source to"
            if ([string]::Equals(
                [IO.Path]::GetFullPath($entry.SourcePath),
                [IO.Path]::GetFullPath($entry.TargetPath),
                [StringComparison]::OrdinalIgnoreCase
              )) {
              $comparisonOldPath = $archivedSelectedSourcePath
            }
          }
          Write-Host "PROGRESS: Final target in Xrefs: $([IO.Path]::GetFileName($entry.TargetPath))"
        }

        $existing = if (-not $entry.AddOnly) {
          Get-ChildItem -LiteralPath $entry.TargetDir -File |
            Where-Object { $_.Extension -ieq ".dwg" -and $_.BaseName -ieq $entry.TargetName }
        }
        Write-Host "PROGRESS: Checking exact target-name collisions for '$($entry.TargetName)' in $($entry.TargetDir)"
        foreach ($existingItem in $existing) {
          if ($existingItem.FullName -ne $workingPath) {
            $origPath = $existingItem.FullName
            $archivedCollisionPath = Move-FileToArchive -FilePath $origPath -ArchiveRoot $entry.TargetDir -Message "Archived existing file to"
            $archivedCollisionPaths.Add([pscustomobject]@{ Orig = $origPath; Archived = $archivedCollisionPath })
            if ($existingItem.Extension -ieq ".dwg") {
              $comparisonOldPath = $archivedCollisionPath
            }
          }
        }

        if ($workingPath -ne $entry.TargetPath) {
          if ($entry.AddOnly) {
            # Fail without overwriting if a file appeared after review.
            [IO.File]::Move($workingPath, $entry.TargetPath)
          } else {
            Move-Item -LiteralPath $workingPath -Destination $entry.TargetPath -Force
          }
          $workingPath = $entry.TargetPath
          $stagedIncomingPath = ""
        }
        if ([string]::IsNullOrWhiteSpace($outputFolder)) {
          $outputFolder = Split-Path -Parent ([IO.Path]::GetFullPath($workingPath))
        }

        if (
          -not [string]::IsNullOrWhiteSpace($comparisonOldPath) -and
          (Test-Path -LiteralPath $comparisonOldPath -PathType Leaf) -and
          (Test-Path -LiteralPath $workingPath -PathType Leaf)
        ) {
          $comparisonPairs += [pscustomobject]@{
            NewPath = [IO.Path]::GetFullPath($workingPath)
            OldPath = [IO.Path]::GetFullPath($comparisonOldPath)
            Label   = $entry.TargetBase
          }
        }
        $i = $entry.Index
        Write-Host "PROGRESS: Processing $i of $($sourceItems.Count): $([IO.Path]::GetFileName($workingPath))"
        $processed += $workingPath
      }
      catch {
        if (-not [string]::IsNullOrWhiteSpace($stagedIncomingPath) -and (Test-Path -LiteralPath $stagedIncomingPath -PathType Leaf)) {
          Remove-Item -LiteralPath $stagedIncomingPath -Force -ErrorAction SilentlyContinue
        }
        foreach ($pair in $archivedCollisionPaths) {
          if ((Test-Path -LiteralPath $pair.Archived -PathType Leaf) -and -not (Test-Path -LiteralPath $pair.Orig -PathType Leaf)) {
            Move-Item -LiteralPath $pair.Archived -Destination $pair.Orig -ErrorAction SilentlyContinue
          }
        }
        if (-not [string]::IsNullOrWhiteSpace($archivedSelectedSourcePath) -and
            (Test-Path -LiteralPath $archivedSelectedSourcePath -PathType Leaf) -and
            -not (Test-Path -LiteralPath $entry.SourcePath -PathType Leaf)) {
          Move-Item -LiteralPath $archivedSelectedSourcePath -Destination $entry.SourcePath -ErrorAction SilentlyContinue
        }
        $reason = "Failed to finalize $($entry.Name) - $_"
        Write-Host "PROGRESS: ERROR: $reason"
        $failed += $entry.DisplayPath
        $failedReasons.Add($reason)
      }
    }
  }
}
finally {
  $resolvedTemp = [IO.Path]::GetFullPath($sourceTempRoot)
  $expectedTempParent = [IO.Path]::GetFullPath($env:TEMP).TrimEnd('\') + '\'
  if ($resolvedTemp.StartsWith($expectedTempParent, [StringComparison]::OrdinalIgnoreCase) -and
      [IO.Path]::GetFileName($resolvedTemp).StartsWith('acies-clean-xrefs-sources-')) {
    Remove-Item -LiteralPath $resolvedTemp -Recurse -Force -ErrorAction SilentlyContinue
  }
}

Write-Progress -Activity "Processing DWGs" -Completed

if ($failed.Count) {
  foreach ($summaryReason in @($failedReasons | Select-Object -First 10)) {
    Write-Host "PROGRESS: ERROR: $summaryReason"
  }
  Write-Host "PROGRESS: ERROR: $($failed.Count) of $($sourceItems.Count) file(s) failed to process."
}
else {
  Write-Host "PROGRESS: Successfully processed $($sourceItems.Count) drawing(s)."
}

foreach ($pair in @($comparisonPairs | Where-Object { $failed -notcontains ([string]$_.NewPath) })) {
  $pairJson = [ordered]@{
    newPath = [string]$pair.NewPath
    oldPath = [string]$pair.OldPath
    label = [string]$pair.Label
  } | ConvertTo-Json -Compress
  Write-Host "PROGRESS: DWG_COMPARE_PAIR: $pairJson"
}

if (-not [string]::IsNullOrWhiteSpace($outputFolder)) {
  Write-Host "PROGRESS: OUTPUT_FOLDER: $outputFolder"
}

if ($failed.Count) {
  exit 1
}
