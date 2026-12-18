<#
Lists or verifies the ACIES-authored binaries that should be Authenticode-signed
before packaging into the portable zip and Inno Setup installer.

Third-party DLLs inside _internal (Python, Microsoft runtime, OpenCV, NuGet
packages) are intentionally excluded so we do not strip or overwrite their
existing publisher signatures.

Usage:
  # List ACIES bundle binaries (one absolute path per line):
  .\build-config\sign-targets.ps1 -BundleDir "dist\ACIES Scheduler"

  # Verify valid Authenticode signatures + timestamps on bundle binaries and/or installer:
  .\build-config\sign-targets.ps1 -BundleDir "dist\ACIES Scheduler" -Verify
  .\build-config\sign-targets.ps1 -InstallerPath "dist\setup\acies-scheduler-setup.exe" -Verify
#>
[CmdletBinding()]
param(
    [string]$BundleDir,
    [string]$InstallerPath,
    [switch]$Verify
)

$ErrorActionPreference = "Stop"

# Relative paths of ACIES-owned executables and AutoCAD helper DLLs inside the PyInstaller folder.
$requiredBundleTargets = @(
    "ACIES Scheduler.exe",
    "acies-pdf-tools.exe"
)

$optionalBundleTargets = @(
    "_internal\scripts\StripRefPaths.dll",
    "_internal\scripts\PrepareXrefs-bin\net48\PrepareXrefs.dll",
    "_internal\scripts\PrepareXrefs-bin\net8.0-windows\PrepareXrefs.dll",
    "_internal\scripts\XrefsAndLayersWorker-bin\net48\XrefsAndLayersWorker.dll",
    "_internal\scripts\XrefsAndLayersWorker-bin\net8.0-windows\XrefsAndLayersWorker.dll",
    "_internal\scripts\CleanCAD-bin\net48\AutoCADCommands.CleanCADCommands.dll",
    "_internal\scripts\CleanCAD-bin\net8.0-windows\AutoCADCommands.CleanCADCommands.dll",
    "_internal\scripts\SheetSetup-bin\net48\SheetSetup.dll",
    "_internal\scripts\SheetSetup-bin\net8.0-windows\SheetSetup.dll"
)

$targets = New-Object System.Collections.Generic.List[string]

if ($BundleDir) {
    $resolvedBundle = (Resolve-Path -LiteralPath $BundleDir).Path
    foreach ($rel in $requiredBundleTargets) {
        $full = Join-Path $resolvedBundle $rel
        if (-not (Test-Path -LiteralPath $full)) {
            throw "Required signing target not found: $full"
        }
        $targets.Add($full)
    }
    foreach ($rel in $optionalBundleTargets) {
        $full = Join-Path $resolvedBundle $rel
        if (Test-Path -LiteralPath $full) {
            $targets.Add($full)
        }
    }
}

if ($InstallerPath) {
    if (-not (Test-Path -LiteralPath $InstallerPath)) {
        throw "Installer signing target not found: $InstallerPath"
    }
    $targets.Add((Resolve-Path -LiteralPath $InstallerPath).Path)
}

if ($targets.Count -eq 0) {
    throw "Pass -BundleDir and/or -InstallerPath."
}

if (-not $Verify) {
    foreach ($path in $targets) {
        Write-Output $path
    }
    exit 0
}

$failures = New-Object System.Collections.Generic.List[string]
foreach ($path in $targets) {
    $sig = Get-AuthenticodeSignature -LiteralPath $path
    if ($sig.Status -ne "Valid") {
        $failures.Add("$path (Status=$($sig.Status): $($sig.StatusMessage))")
        continue
    }
    if (-not $sig.TimeStamperCertificate) {
        $failures.Add("$path (Valid signature, but missing RFC 3161 timestamp)")
        continue
    }
    Write-Host "Verified signature: $path [$($sig.SignerCertificate.Subject)]" -ForegroundColor Green
}

if ($failures.Count -gt 0) {
    throw ("Authenticode signature verification failed:`n - " + ($failures -join "`n - "))
}
