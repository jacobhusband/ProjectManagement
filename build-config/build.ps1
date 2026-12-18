[CmdletBinding()]
param(
    # Include only public configuration; users enter their own AI API keys.
    [switch]$ForDistribution,
    # Build the PyInstaller bundle and portable zip without compiling the Inno Setup installer.
    [switch]$PortableOnly,
    # Stop after building and verifying dist\ACIES Scheduler (used by CI to sign binaries before packaging).
    [switch]$SkipPackaging,
    # Package an already-built (and optionally signed) dist\ACIES Scheduler folder into portable zip and installer.
    [switch]$PackageOnly
)

$ErrorActionPreference = "Stop"
$originalBuildEnvFile = $env:ACIES_BUILD_ENV_FILE

if ($SkipPackaging -and $PackageOnly) {
    throw "-SkipPackaging and -PackageOnly cannot be combined."
}

function Invoke-CheckedCommand {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Description,
        [Parameter(Mandatory = $true)]
        [scriptblock]$Command
    )

    $global:LASTEXITCODE = 0
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Description failed with exit code $LASTEXITCODE."
    }
}

function Assert-PathExists {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path,
        [Parameter(Mandatory = $true)]
        [string]$Message
    )

    if (-not (Test-Path $Path)) {
        throw $Message
    }
}

function Test-PythonImports {
    param(
        [Parameter(Mandatory = $true)]
        [string]$PythonPath,
        [Parameter(Mandatory = $true)]
        [string[]]$Modules
    )

    $quotedModules = $Modules | ForEach-Object { "'$_'" }
    $importScript = "import importlib.util, sys; missing = [name for name in [" + ($quotedModules -join ", ") + "] if importlib.util.find_spec(name) is None]; sys.exit(0 if not missing else 1)"

    $global:LASTEXITCODE = 0
    & $PythonPath -c $importScript 1>$null 2>$null
    return $LASTEXITCODE -eq 0
}

function Ensure-HeifBuildDependencies {
    param(
        [Parameter(Mandatory = $true)]
        [string]$PythonPath,
        [Parameter(Mandatory = $true)]
        [string]$RequirementsPath
    )

    $heifModules = @("pillow_heif", "_pillow_heif")
    Write-Host "Checking HEIF build dependencies in .venv..." -ForegroundColor Gray
    if (Test-PythonImports -PythonPath $PythonPath -Modules $heifModules) {
        Write-Host "HEIF build dependencies already available in .venv." -ForegroundColor Gray
        return
    }

    Write-Host "Missing HEIF build dependencies in .venv. Installing from requirements.txt..." -ForegroundColor Yellow
    Invoke-CheckedCommand -Description "pip install -r requirements.txt" -Command {
        & $PythonPath -m pip install -r $RequirementsPath
    }

    if (-not (Test-PythonImports -PythonPath $PythonPath -Modules $heifModules)) {
        throw "HEIF build dependencies are still unavailable after installing $RequirementsPath."
    }

    Write-Host "HEIF build dependencies repaired in .venv." -ForegroundColor Green
}

function Test-PyInstallerArchiveContains {
    param(
        [Parameter(Mandatory = $true)]
        [string]$PythonPath,
        [Parameter(Mandatory = $true)]
        [string]$ArchivePath,
        [Parameter(Mandatory = $true)]
        [string]$Pattern
    )

    $global:LASTEXITCODE = 0
    $archiveOutput = & $PythonPath -m PyInstaller.utils.cliutils.archive_viewer $ArchivePath -r -b 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to inspect PyInstaller archive at $ArchivePath."
    }

    return [bool]($archiveOutput | Select-String -Pattern $Pattern -Quiet)
}

function Ensure-WebView2Bootstrapper {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    # Setup embeds this small Microsoft installer and runs it on PCs that lack the
    # WebView2 Runtime (see build-config\setup.iss). Reuse a copy from an earlier build.
    if (-not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType Directory -Force -Path (Split-Path $Path -Parent) | Out-Null
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $partialPath = "$Path.download"
        # Microsoft's permanent link to the current Evergreen bootstrapper (about 2 MB).
        Invoke-WebRequest -Uri "https://go.microsoft.com/fwlink/p/?LinkId=2124703" -OutFile $partialPath -UseBasicParsing
        Move-Item -LiteralPath $partialPath -Destination $Path -Force
    }

    $signature = Get-AuthenticodeSignature -LiteralPath $Path
    if ($signature.Status -ne "Valid" -or $signature.SignerCertificate.Subject -notmatch "O=Microsoft Corporation") {
        Remove-Item -LiteralPath $Path -Force
        throw "The WebView2 bootstrapper is not signed by Microsoft Corporation (signature status: $($signature.Status)). It was deleted; run the build again."
    }
}

function Assert-ExecutableVersionMetadata {
    param(
        [Parameter(Mandatory = $true)]
        [string]$ExecutablePath,
        [Parameter(Mandatory = $true)]
        [string]$ExpectedVersion,
        [Parameter(Mandatory = $true)]
        [string]$ExpectedOriginalFilename
    )

    $info = (Get-Item -LiteralPath $ExecutablePath).VersionInfo
    if ($info.CompanyName -ne "ACIES Engineering") {
        throw "Unexpected CompanyName metadata on ${ExecutablePath}: '$($info.CompanyName)'"
    }
    if ($info.ProductName -ne "ACIES Scheduler") {
        throw "Unexpected ProductName metadata on ${ExecutablePath}: '$($info.ProductName)'"
    }
    if ($info.OriginalFilename -ne $ExpectedOriginalFilename) {
        throw "Unexpected OriginalFilename metadata on ${ExecutablePath}: '$($info.OriginalFilename)'"
    }
    if ($info.ProductVersion -ne $ExpectedVersion) {
        throw "Unexpected ProductVersion metadata on ${ExecutablePath}: '$($info.ProductVersion)' (expected '$ExpectedVersion')"
    }
}

function New-PortableZip {
    param(
        [Parameter(Mandatory = $true)]
        [string]$BundleOutput,
        [Parameter(Mandatory = $true)]
        [string]$ProjectRoot,
        [Parameter(Mandatory = $true)]
        [string]$PortableOutputDir,
        [Parameter(Mandatory = $true)]
        [string]$AppVersion
    )

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    $stageRoot = Join-Path $ProjectRoot "build\portable-stage"
    $stageAppDir = Join-Path $stageRoot "ACIES Scheduler"
    $zipPath = Join-Path $PortableOutputDir "acies-scheduler-portable.zip"

    if (Test-Path -LiteralPath $stageRoot) {
        Remove-Item -LiteralPath $stageRoot -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $stageAppDir | Out-Null
    New-Item -ItemType Directory -Force -Path $PortableOutputDir | Out-Null

    try {
        Copy-Item -Path (Join-Path $BundleOutput "*") -Destination $stageAppDir -Recurse -Force

        $readmeContent = @"
ACIES Scheduler $AppVersion (Portable)
======================================

How to run
----------
1. Extract this entire "ACIES Scheduler" folder to any writable location
   (for example, C:\Tools\ACIES Scheduler or your Desktop).
2. Double-click "ACIES Scheduler.exe" to launch. No installer or administrator
   rights are required.

Requirements
------------
- Windows 10 (version 1607 or newer) or Windows 11 (64-bit)
- Microsoft Edge WebView2 Runtime (already pre-installed on Windows 11 and
  most Windows 10 PCs; if missing, the app will prompt with a download link)

Where your data is stored
-------------------------
- Default mode: Your projects, notes, timesheets, and settings are saved in
  "%USERPROFILE%\Documents\ProjectManagementApp". Keeping data in Documents
  means upgrading to a newer portable zip preserves all of your work.
- Self-contained / USB-stick mode: To store all data inside this folder
  instead, create an empty file named "portable.flag" next to
  "ACIES Scheduler.exe". Data will then be saved in a "data" subfolder beside
  the app.
"@
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText((Join-Path $stageAppDir "PORTABLE-README.txt"), $readmeContent, $utf8NoBom)

        if (Test-Path -LiteralPath $zipPath) {
            Remove-Item -LiteralPath $zipPath -Force
        }
        [System.IO.Compression.ZipFile]::CreateFromDirectory(
            $stageAppDir,
            $zipPath,
            [System.IO.Compression.CompressionLevel]::Optimal,
            $true
        )
    } finally {
        if (Test-Path -LiteralPath $stageRoot) {
            Remove-Item -LiteralPath $stageRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    Assert-PathExists -Path $zipPath -Message "Portable zip creation finished without producing $zipPath."

    $archive = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
    try {
        $entryNames = @($archive.Entries | ForEach-Object { $_.FullName -replace '\\', '/' })
    } finally {
        $archive.Dispose()
    }
    foreach ($requiredEntry in @(
        "ACIES Scheduler/ACIES Scheduler.exe",
        "ACIES Scheduler/ACIES Scheduler.exe.config",
        "ACIES Scheduler/acies-pdf-tools.exe",
        "ACIES Scheduler/PORTABLE-README.txt"
    )) {
        if ($entryNames -notcontains $requiredEntry) {
            throw "Portable zip $zipPath is missing required entry: $requiredEntry"
        }
    }

    return $zipPath
}

try {
    Write-Host "###################################" -ForegroundColor Cyan
    Write-Host "#      Building ACIES Scheduler     #" -ForegroundColor Cyan
    Write-Host "###################################" -ForegroundColor Cyan

    # Pin the build to the repo-local virtualenv so editor-integrated shells do not change behavior.
    $projectRoot = Split-Path $PSScriptRoot -Parent
    $bundleOutput = Join-Path $projectRoot "dist\ACIES Scheduler"
    $bundleInternal = Join-Path $bundleOutput "_internal"
    $portableOutput = Join-Path $projectRoot "dist\portable"
    $setupOutput = Join-Path $projectRoot "dist\setup"

    $versionPath = Join-Path $projectRoot "VERSION"
    Assert-PathExists -Path $versionPath -Message "VERSION file not found at $versionPath."
    $appVersion = (Get-Content -Raw $versionPath).Trim()
    if (-not $appVersion) {
        throw "VERSION file is empty."
    }

    if (-not $PackageOnly) {
        $venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
        $requirementsPath = Join-Path $projectRoot "requirements.txt"
        $pyInstallerSpecPath = Join-Path $projectRoot "build-config\ACIES Scheduler.spec"
        $envPath = Join-Path $projectRoot ".env"
        Assert-PathExists -Path $venvPython -Message "Repo-local Python interpreter not found at $venvPython. Create or refresh .venv before building."
        Assert-PathExists -Path $requirementsPath -Message "requirements.txt not found at $requirementsPath."
        Assert-PathExists -Path $pyInstallerSpecPath -Message "PyInstaller spec not found at $pyInstallerSpecPath."
        Assert-PathExists -Path $envPath -Message "Required build configuration file not found at $envPath. Copy .env.example to .env, fill in the required values, and rebuild."
        # PyInstaller copies .env into the installer, and the installer is published publicly, so
        # anyone can read it. The release workflow leaves the Gemini key out; a local .env used for
        # running from source usually has one, so say so before it ends up in a build.
        if ($ForDistribution) {
            $distributionEnvPath = Join-Path $projectRoot "build\distribution-config\.env"
            Invoke-CheckedCommand -Description "Prepare distribution configuration" -Command {
                & $venvPython (Join-Path $PSScriptRoot "distribution_env.py") $envPath $distributionEnvPath
            }
            $env:ACIES_BUILD_ENV_FILE = $distributionEnvPath
            Write-Host "Distribution build: personal API keys are excluded; public configuration is included." -ForegroundColor Gray
        } else {
            $env:ACIES_BUILD_ENV_FILE = $envPath
        }
        if (-not $ForDistribution -and (Get-Content -Raw -LiteralPath $envPath) -match '(?m)^\s*GOOGLE_API_KEY\s*=\s*["'']?[^"''\s]') {
            Write-Warning ".env contains GOOGLE_API_KEY, so it will be bundled into this build. Do not publish or share this installer; the release workflow builds without it."
        }
        Write-Host "Using Python: $venvPython" -ForegroundColor Gray
        Write-Host "Using PyInstaller spec: $pyInstallerSpecPath" -ForegroundColor Gray
        Ensure-HeifBuildDependencies -PythonPath $venvPython -RequirementsPath $requirementsPath
        if (-not (Test-PythonImports -PythonPath $venvPython -Modules @("numpy", "PIL"))) {
            Write-Host "Missing Symbol Counter build dependencies. Installing from requirements.txt..." -ForegroundColor Yellow
            Invoke-CheckedCommand -Description "pip install -r requirements.txt" -Command {
                & $venvPython -m pip install -r $requirementsPath
            }
        }
        if (-not (Test-PythonImports -PythonPath $venvPython -Modules @("numpy", "PIL"))) {
            throw "Symbol Counter build dependencies (numpy and PIL) are unavailable in .venv."
        }
        Invoke-CheckedCommand -Description "PyInstaller availability check" -Command { & $venvPython -m PyInstaller --version | Out-Null }

        $wireSizerDir = Join-Path $projectRoot "WireSizerApplication"
        $wireSizerPackageJson = Join-Path $wireSizerDir "package.json"
        $wireSizerDist = Join-Path $wireSizerDir "dist"
        $wireSizerIndex = Join-Path $wireSizerDist "index.html"
        $projectPagesEditorDir = Join-Path $projectRoot "project-pages-editor"
        $projectPagesEditorPackageJson = Join-Path $projectPagesEditorDir "package.json"
        $projectPagesEditorDist = Join-Path $projectPagesEditorDir "dist"
        $projectPagesEditorBundle = Join-Path $projectPagesEditorDist "project-pages-editor.js"
        Assert-PathExists -Path $wireSizerDir -Message "WireSizerApplication folder not found at $wireSizerDir."
        Assert-PathExists -Path $wireSizerPackageJson -Message "Wire Sizer package.json not found at $wireSizerPackageJson."
        Assert-PathExists -Path $projectPagesEditorDir -Message "Project Pages editor folder not found at $projectPagesEditorDir."
        Assert-PathExists -Path $projectPagesEditorPackageJson -Message "Project Pages editor package.json not found at $projectPagesEditorPackageJson."

        $npmCmd = Get-Command npm -ErrorAction SilentlyContinue
        if (-not $npmCmd) {
            throw "npm not found on PATH. Install Node.js/npm before building."
        }
        $npmExecutable = $npmCmd.Source

        Write-Host "`n[1/4] Building Wire Sizer frontend..." -ForegroundColor Yellow
        Write-Host "Using npm: $npmExecutable" -ForegroundColor Gray
        Push-Location $wireSizerDir
        try {
            if (-not (Test-Path "node_modules")) {
                Invoke-CheckedCommand -Description "npm install" -Command { & $npmExecutable install }
            }
            Invoke-CheckedCommand -Description "npm run build" -Command { & $npmExecutable run build }
        } finally {
            Pop-Location
        }
        Assert-PathExists -Path $wireSizerDist -Message "Wire Sizer build completed without producing $wireSizerDist."
        Assert-PathExists -Path $wireSizerIndex -Message "Wire Sizer build output is missing $wireSizerIndex."

        Write-Host "`n[1b/4] Building Project Pages editor frontend..." -ForegroundColor Yellow
        Push-Location $projectPagesEditorDir
        try {
            if (-not (Test-Path "node_modules")) {
                Invoke-CheckedCommand -Description "npm install" -Command { & $npmExecutable install }
            }
            Invoke-CheckedCommand -Description "npm run build" -Command { & $npmExecutable run build }
        } finally {
            Pop-Location
        }
        Assert-PathExists -Path $projectPagesEditorDist -Message "Project Pages editor build completed without producing $projectPagesEditorDist."
        Assert-PathExists -Path $projectPagesEditorBundle -Message "Project Pages editor build output is missing $projectPagesEditorBundle."

        # Clean Drawings runs this AutoCAD worker itself, so users need not install the plugin.
        Write-Host "`n[1c/4] Fetching the Clean Drawings AutoCAD worker..." -ForegroundColor Yellow
        Invoke-CheckedCommand -Description "Fetch Clean Drawings worker" -Command {
            & $venvPython (Join-Path $PSScriptRoot "fetch_clean_cad_worker.py")
        }

        Write-Host "`n[2/4] Bundling application with PyInstaller..." -ForegroundColor Yellow

        foreach ($path in @($bundleOutput, $portableOutput, $setupOutput)) {
            $resolvedOutput = [System.IO.Path]::GetFullPath($path)
            $expectedParent = [System.IO.Path]::GetFullPath((Join-Path $projectRoot "dist"))
            if ((Split-Path $resolvedOutput -Parent) -ne $expectedParent) {
                throw "Refusing to clean output outside the project's dist directory: $resolvedOutput"
            }
            if (Test-Path $path) {
                Write-Host "Cleaning $path" -ForegroundColor Gray
                Remove-Item -Recurse -Force $path
            }
        }

        Push-Location $projectRoot
        try {
            $pyInstallerWorkPath = Join-Path $projectRoot "build\pyinstaller"
            $pyInstallerDistPath = Join-Path $projectRoot "dist"
            $pyInstallerArgs = @(
                "--noconfirm", "--clean",
                "--distpath", $pyInstallerDistPath,
                "--workpath", $pyInstallerWorkPath,
                $pyInstallerSpecPath
            )

            Invoke-CheckedCommand -Description "PyInstaller build" -Command { & $venvPython -m PyInstaller $pyInstallerArgs }
        } finally {
            Pop-Location
        }

        # Ship the .NET Framework host config next to ACIES Scheduler.exe so pythonnet /
        # WebView2 assemblies load cleanly after extracting a downloaded portable zip
        # (Mark of the Web) or launching from a network share.
        $exeConfigSource = Join-Path $PSScriptRoot "ACIES Scheduler.exe.config"
        Assert-PathExists -Path $exeConfigSource -Message "Missing .NET host config at $exeConfigSource."
        Copy-Item -LiteralPath $exeConfigSource -Destination (Join-Path $bundleOutput "ACIES Scheduler.exe.config") -Force

        $expectedBundleFiles = @(
            (Join-Path $bundleOutput "ACIES Scheduler.exe"),
            (Join-Path $bundleOutput "ACIES Scheduler.exe.config"),
            # The console helper the publish script runs its PDF steps with (no system Python needed).
            (Join-Path $bundleOutput "acies-pdf-tools.exe"),
            (Join-Path $bundleInternal "scripts\AutoCadDiscovery.ps1"),
            (Join-Path $bundleInternal "index.html"),
            (Join-Path $bundleInternal "styles.css"),
            (Join-Path $bundleInternal "industry.css"),
            (Join-Path $bundleInternal "modern-workspace.css"),
            (Join-Path $bundleInternal "deliverables-workspace.css"),
            (Join-Path $bundleInternal "assets\acies-modern-logo.png"),
            (Join-Path $bundleInternal "assets\title24\energycodeace.indoor.page1.options.json"),
            (Join-Path $bundleInternal "industry-projects.js"),
            (Join-Path $bundleInternal "industry-shell.js"),
            (Join-Path $bundleInternal "script.js"),
            (Join-Path $bundleInternal "symbol_counter.css"),
            (Join-Path $bundleInternal "symbol_counter_ui.js"),
            (Join-Path $bundleInternal "panel_schedule_export.css"),
            (Join-Path $bundleInternal "panel_schedule_export_ui.js"),
            (Join-Path $bundleInternal "vendor\chart.umd.min.js"),
            (Join-Path $bundleInternal "CircuitBreakerAI\ElectricalPanels\Template.xlsx"),
            (Join-Path $bundleInternal "WireSizerApplication\dist\index.html"),
            (Join-Path $bundleInternal "project-pages-editor\dist\project-pages-editor.js"),
            (Join-Path $bundleInternal "scripts\shrink_pdf.py"),
            (Join-Path $bundleInternal "scripts\CleanCAD-bin\net48\AutoCADCommands.CleanCADCommands.dll"),
            (Join-Path $bundleInternal "scripts\CleanCAD-bin\net8.0-windows\AutoCADCommands.CleanCADCommands.dll")
        )
        foreach ($expectedPath in $expectedBundleFiles) {
            Assert-PathExists -Path $expectedPath -Message "PyInstaller bundle is missing expected output: $expectedPath"
        }

        # With no arguments the strip helper prints its usage and exits 2. Reaching that point
        # proves the bundled helper starts and can import PyMuPDF; a broken bundle exits 1.
        $pdfHelperExecutable = Join-Path $bundleOutput "acies-pdf-tools.exe"
        # The usage text goes to stderr, which Windows PowerShell 5.1 turns into a terminating
        # error while ErrorActionPreference is Stop, so relax it just for this call.
        $previousErrorActionPreference = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $global:LASTEXITCODE = 0
            $pdfHelperOutput = (& $pdfHelperExecutable "strip_pdf_layers.py" 2>&1 | Out-String)
            $pdfHelperExitCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $previousErrorActionPreference
        }
        if ($pdfHelperExitCode -ne 2 -or $pdfHelperOutput -notmatch "Usage: python strip_pdf_layers.py") {
            throw "The bundled PDF helper did not start correctly (exit code $pdfHelperExitCode): $pdfHelperOutput"
        }
        Write-Host "Verified bundled PDF helper: $pdfHelperExecutable" -ForegroundColor Gray

        $bundleExecutable = Join-Path $bundleOutput "ACIES Scheduler.exe"
        Assert-ExecutableVersionMetadata -ExecutablePath $bundleExecutable -ExpectedVersion $appVersion -ExpectedOriginalFilename "ACIES Scheduler.exe"
        Assert-ExecutableVersionMetadata -ExecutablePath $pdfHelperExecutable -ExpectedVersion $appVersion -ExpectedOriginalFilename "acies-pdf-tools.exe"
        Write-Host "Verified Windows version metadata on both executables ($appVersion)." -ForegroundColor Gray

        $heifPackagePath = Join-Path $bundleInternal "pillow_heif"
        $heifPackageBundled = (Test-Path $heifPackagePath) -or (Test-PyInstallerArchiveContains -PythonPath $venvPython -ArchivePath $bundleExecutable -Pattern "^\s*pillow_heif($|\.)")
        if (-not $heifPackageBundled) {
            throw "PyInstaller bundle is missing the pillow_heif package in $bundleOutput."
        }

        $heifNativeModule = Get-ChildItem -Path $bundleInternal -Filter "_pillow_heif*.pyd" -File -Recurse | Select-Object -First 1
        if (-not $heifNativeModule) {
            throw "PyInstaller bundle is missing the HEIF native module (_pillow_heif*.pyd) in $bundleInternal."
        }

        Write-Host "Verified bundled HEIF runtime: $($heifNativeModule.FullName)" -ForegroundColor Gray
    } else {
        Assert-PathExists -Path (Join-Path $bundleOutput "ACIES Scheduler.exe") -Message "Existing PyInstaller bundle not found at $bundleOutput. Run build.ps1 without -PackageOnly first."
        Assert-PathExists -Path (Join-Path $bundleOutput "acies-pdf-tools.exe") -Message "Existing bundled PDF helper not found at $bundleOutput."
        foreach ($path in @($portableOutput, $setupOutput)) {
            $resolvedOutput = [System.IO.Path]::GetFullPath($path)
            $expectedParent = [System.IO.Path]::GetFullPath((Join-Path $projectRoot "dist"))
            if ((Split-Path $resolvedOutput -Parent) -ne $expectedParent) {
                throw "Refusing to clean output outside the project's dist directory: $resolvedOutput"
            }
            if (Test-Path $path) {
                Write-Host "Cleaning $path" -ForegroundColor Gray
                Remove-Item -Recurse -Force $path
            }
        }
    }

    if ($SkipPackaging) {
        Write-Host "`n###################################" -ForegroundColor Green
        Write-Host "#      Bundle build complete!       #" -ForegroundColor Green
        Write-Host "###################################" -ForegroundColor Green
        Write-Host "Bundle ready at: dist\ACIES Scheduler"
        exit 0
    }

    Write-Host "`n[3/4] Creating portable zip archive..." -ForegroundColor Yellow
    $portableZipPath = New-PortableZip -BundleOutput $bundleOutput -ProjectRoot $projectRoot -PortableOutputDir $portableOutput -AppVersion $appVersion
    Write-Host "Portable archive created at: $portableZipPath" -ForegroundColor Gray

    if ($PortableOnly) {
        Write-Host "`n###################################" -ForegroundColor Green
        Write-Host "#     Portable build complete!      #" -ForegroundColor Green
        Write-Host "###################################" -ForegroundColor Green
        Write-Host "Portable zip created at: dist\portable\acies-scheduler-portable.zip"
        exit 0
    }

    Write-Host "`n[4/4] Creating installer with Inno Setup..." -ForegroundColor Yellow

    $possiblePaths = @(
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles(x86)\Inno Setup 6\iscc.exe",
        "$env:ProgramFiles\Inno Setup 6\iscc.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\iscc.exe"
    )

    $isccPath = $null
    foreach ($path in $possiblePaths) {
        if (Test-Path $path) {
            $isccPath = $path
            break
        }
    }

    if (-not $isccPath) {
        throw "Inno Setup Compiler (iscc.exe) not found. Checked paths: $($possiblePaths -join ', ')"
    }

    Write-Host "Found Inno Setup at: $isccPath" -ForegroundColor Gray

    Write-Host "Fetching the WebView2 Runtime bootstrapper for the installer..." -ForegroundColor Gray
    Ensure-WebView2Bootstrapper -Path (Join-Path $projectRoot "build\webview2\MicrosoftEdgeWebview2Setup.exe")
    Invoke-CheckedCommand -Description "Inno Setup compilation" -Command {
        & $isccPath "/DMyAppVersion=$appVersion" (Join-Path $PSScriptRoot "setup.iss")
    }

    $installerPath = Join-Path $setupOutput "acies-scheduler-setup.exe"
    Assert-PathExists -Path $installerPath -Message "Inno Setup finished without producing $installerPath."

    Write-Host "`n###################################" -ForegroundColor Green
    Write-Host "#      Build process complete!      #" -ForegroundColor Green
    Write-Host "###################################" -ForegroundColor Green
    Write-Host "Portable zip created at: dist\portable\acies-scheduler-portable.zip"
    Write-Host "Installer created at:    dist\setup\acies-scheduler-setup.exe"
} catch {
    Write-Error $_
    exit 1
} finally {
    $env:ACIES_BUILD_ENV_FILE = $originalBuildEnvFile
}
