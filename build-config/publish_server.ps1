[CmdletBinding()]
param(
    # Network folder where coworkers double-click ACIES Scheduler.exe.
    [string]$TargetDir = "P:\Users\Jacob",
    # Existing portable zip to publish. Defaults to dist\portable\acies-scheduler-portable.zip.
    [string]$ZipPath = "",
    # Run build-config\build.ps1 -PortableOnly before publishing.
    [switch]$Build,
    # Forward -ForDistribution when -Build is specified (excludes personal API keys).
    [switch]$ForDistribution,
    # Build the launcher and stage dist\server without copying anything to TargetDir.
    [switch]$StageOnly,
    # Keep the _acies-scheduler payload folder visible instead of setting the Hidden attribute.
    [switch]$NoHidePayloadDir,
    # Number of versioned zip archives to retain in _acies-scheduler on the server.
    [int]$KeepOldBuilds = 2,
    # Overwrite an existing company-defaults.json on the server (default preserves custom server edits).
    [switch]$OverwriteCompanyDefaults
)

$ErrorActionPreference = "Stop"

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

    if (-not (Test-Path -LiteralPath $Path)) {
        throw $Message
    }
}

function ConvertTo-FourPartVersion {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Version
    )

    $parts = @($Version.Trim().Split('.'))
    if ($parts.Count -lt 1 -or $parts.Count -gt 4) {
        throw "Invalid VERSION value '$Version'."
    }
    $nums = New-Object System.Collections.Generic.List[int]
    foreach ($p in $parts) {
        $n = 0
        if (-not [int]::TryParse($p, [ref]$n) -or $n -lt 0) {
            throw "Invalid numeric segment '$p' in VERSION '$Version'."
        }
        $nums.Add($n)
    }
    while ($nums.Count -lt 4) {
        $nums.Add(0)
    }
    return ($nums -join ".")
}

function Escape-CSharpString {
    param([string]$Value)
    if ($null -eq $Value) { return "" }
    return $Value.Replace("\", "\\").Replace('"', '\"')
}

function Copy-FileAtomically {
    param(
        [Parameter(Mandatory = $true)]
        [string]$SourcePath,
        [Parameter(Mandatory = $true)]
        [string]$DestinationPath
    )

    $destDir = Split-Path -Parent $DestinationPath
    New-Item -ItemType Directory -Force -Path $destDir | Out-Null
    $tmpPath = "$DestinationPath.tmp.$([guid]::NewGuid().ToString('N').Substring(0, 8))"
    try {
        Copy-Item -LiteralPath $SourcePath -Destination $tmpPath -Force
        Move-Item -LiteralPath $tmpPath -Destination $DestinationPath -Force
    } finally {
        if (Test-Path -LiteralPath $tmpPath) {
            Remove-Item -LiteralPath $tmpPath -Force -ErrorAction SilentlyContinue
        }
    }
}

function Write-Utf8NoBomAtomically {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path,
        [Parameter(Mandatory = $true)]
        [string]$Content
    )

    $destDir = Split-Path -Parent $Path
    New-Item -ItemType Directory -Force -Path $destDir | Out-Null
    $tmpPath = "$Path.tmp.$([guid]::NewGuid().ToString('N').Substring(0, 8))"
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    try {
        [System.IO.File]::WriteAllText($tmpPath, $Content, $utf8NoBom)
        Move-Item -LiteralPath $tmpPath -Destination $Path -Force
    } finally {
        if (Test-Path -LiteralPath $tmpPath) {
            Remove-Item -LiteralPath $tmpPath -Force -ErrorAction SilentlyContinue
        }
    }
}

try {
    $projectRoot = Split-Path $PSScriptRoot -Parent
    $versionPath = Join-Path $projectRoot "VERSION"
    $iconPath = Join-Path $projectRoot "assets\acies.ico"
    $launcherSource = Join-Path $PSScriptRoot "server-launcher\ServerLauncher.cs"
    $cscPath = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"

    Assert-PathExists -Path $versionPath -Message "VERSION file not found at $versionPath."
    Assert-PathExists -Path $iconPath -Message "Icon file not found at $iconPath."
    Assert-PathExists -Path $launcherSource -Message "Server launcher source not found at $launcherSource."
    Assert-PathExists -Path $cscPath -Message ".NET Framework C# compiler not found at $cscPath."

    $appVersion = (Get-Content -Raw -LiteralPath $versionPath).Trim()
    if (-not $appVersion) {
        throw "VERSION file is empty."
    }
    $fourPartVersion = ConvertTo-FourPartVersion -Version $appVersion

    if ($Build) {
        Write-Host "Building portable archive first..." -ForegroundColor Cyan
        $buildArgs = @{ PortableOnly = $true }
        if ($ForDistribution) {
            $buildArgs["ForDistribution"] = $true
        }
        Invoke-CheckedCommand -Description "build.ps1 -PortableOnly" -Command {
            & (Join-Path $PSScriptRoot "build.ps1") @buildArgs
        }
    }

    if (-not $ZipPath) {
        $ZipPath = Join-Path $projectRoot "dist\portable\acies-scheduler-portable.zip"
    }
    $ZipPath = [System.IO.Path]::GetFullPath($ZipPath)
    Assert-PathExists -Path $ZipPath -Message "Portable zip not found at $ZipPath. Run with -Build or run build.cmd -PortableOnly first."

    Write-Host "Computing SHA-256 of $ZipPath..." -ForegroundColor Gray
    $zipHash = (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $zipLength = (Get-Item -LiteralPath $ZipPath).Length
    $shortSha = $zipHash.Substring(0, 8)
    $buildId = "$appVersion-$shortSha"
    $versionedZipName = "acies-scheduler-$buildId.zip"

    $payloadSubdirName = "_acies-scheduler"
    $defaultServerPayloadDir = if ($TargetDir) { Join-Path $TargetDir $payloadSubdirName } else { "" }

    $buildTempDir = Join-Path $projectRoot "build\server-launcher"
    $stageRoot = Join-Path $projectRoot "dist\server"
    $stagePayloadDir = Join-Path $stageRoot $payloadSubdirName
    $stageLauncherExe = Join-Path $stageRoot "ACIES Scheduler.exe"

    New-Item -ItemType Directory -Force -Path $buildTempDir | Out-Null
    if (Test-Path -LiteralPath $stageRoot) {
        Remove-Item -LiteralPath $stageRoot -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $stagePayloadDir | Out-Null

    $generatedConfigPath = Join-Path $buildTempDir "LauncherBuildConfig.cs"
    $escapedFallbackDir = Escape-CSharpString $defaultServerPayloadDir
    $generatedConfigContent = @"
using System.Reflection;

[assembly: AssemblyTitle("ACIES Scheduler")]
[assembly: AssemblyDescription("ACIES Scheduler Server Launcher")]
[assembly: AssemblyCompany("ACIES Engineering")]
[assembly: AssemblyProduct("ACIES Scheduler")]
[assembly: AssemblyVersion("$fourPartVersion")]
[assembly: AssemblyFileVersion("$fourPartVersion")]
[assembly: AssemblyInformationalVersion("$appVersion")]

namespace AciesServerLauncher
{
    internal static class LauncherBuildConfig
    {
        public const string DefaultServerPayloadDir = "$escapedFallbackDir";
    }
}
"@
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($generatedConfigPath, $generatedConfigContent, $utf8NoBom)

    Write-Host "Compiling server launcher ACIES Scheduler.exe ($appVersion)..." -ForegroundColor Yellow
    Invoke-CheckedCommand -Description "Compile ServerLauncher.cs" -Command {
        & $cscPath `
            /nologo `
            /target:winexe `
            /optimize+ `
            /platform:anycpu `
            /r:System.dll `
            /r:System.Core.dll `
            /r:System.Drawing.dll `
            /r:System.Windows.Forms.dll `
            /r:System.IO.Compression.dll `
            /r:System.IO.Compression.FileSystem.dll `
            /r:System.Runtime.Serialization.dll `
            "/win32icon:$iconPath" `
            "/out:$stageLauncherExe" `
            $launcherSource `
            $generatedConfigPath
    }

    Assert-PathExists -Path $stageLauncherExe -Message "Compiler finished without producing $stageLauncherExe."

    $verInfo = (Get-Item -LiteralPath $stageLauncherExe).VersionInfo
    if ($verInfo.CompanyName -ne "ACIES Engineering" -or $verInfo.ProductName -ne "ACIES Scheduler") {
        throw "Unexpected version metadata on $stageLauncherExe (Company='$($verInfo.CompanyName)', Product='$($verInfo.ProductName)')."
    }

    $manifestObject = [ordered]@{
        version  = $appVersion
        buildId  = $buildId
        zipFile  = $versionedZipName
        zipBytes = $zipLength
        sha256   = $zipHash
    }
    $manifestJson = ($manifestObject | ConvertTo-Json -Depth 4) + "`n"

    $stageZipPath = Join-Path $stagePayloadDir $versionedZipName
    $stageManifestPath = Join-Path $stagePayloadDir "manifest.json"
    Copy-Item -LiteralPath $ZipPath -Destination $stageZipPath -Force
    [System.IO.File]::WriteAllText($stageManifestPath, $manifestJson, $utf8NoBom)

    $companyDefaultsSrc = Join-Path $PSScriptRoot "company-defaults.json"
    $setupScriptSrc = Join-Path $PSScriptRoot "setup-coworker.ps1"
    $setupCmdSrc = Join-Path $PSScriptRoot "Setup Coworker PC.cmd"
    if (Test-Path -LiteralPath $companyDefaultsSrc) {
        Copy-Item -LiteralPath $companyDefaultsSrc -Destination (Join-Path $stagePayloadDir "company-defaults.json") -Force
    }
    if (Test-Path -LiteralPath $setupScriptSrc) {
        Copy-Item -LiteralPath $setupScriptSrc -Destination (Join-Path $stageRoot "setup-coworker.ps1") -Force
    }
    if (Test-Path -LiteralPath $setupCmdSrc) {
        Copy-Item -LiteralPath $setupCmdSrc -Destination (Join-Path $stageRoot "Setup Coworker PC.cmd") -Force
    }

    $launcherKb = [math]::Round((Get-Item -LiteralPath $stageLauncherExe).Length / 1KB, 1)
    Write-Host "Staged server bundle at: $stageRoot" -ForegroundColor Green
    Write-Host "  Launcher: ACIES Scheduler.exe ($launcherKb KB)" -ForegroundColor Gray
    Write-Host "  Build ID: $buildId" -ForegroundColor Gray

    if ($StageOnly) {
        exit 0
    }

    Assert-PathExists -Path $TargetDir -Message "Target server directory not found or unreachable: $TargetDir"

    $targetPayloadDir = Join-Path $TargetDir $payloadSubdirName
    $targetZipPath = Join-Path $targetPayloadDir $versionedZipName
    $targetManifestPath = Join-Path $targetPayloadDir "manifest.json"
    $targetLauncherExe = Join-Path $TargetDir "ACIES Scheduler.exe"

    New-Item -ItemType Directory -Force -Path $targetPayloadDir | Out-Null
    if (-not $NoHidePayloadDir) {
        try {
            $dirItem = Get-Item -LiteralPath $targetPayloadDir -Force
            if (-not ($dirItem.Attributes -band [System.IO.FileAttributes]::Hidden)) {
                $dirItem.Attributes = $dirItem.Attributes -bor [System.IO.FileAttributes]::Hidden
            }
        } catch {
            Write-Warning "Could not mark $targetPayloadDir as hidden: $_"
        }
    }

    $needZipUpload = $true
    if (Test-Path -LiteralPath $targetZipPath) {
        $existingLen = (Get-Item -LiteralPath $targetZipPath).Length
        if ($existingLen -eq $zipLength) {
            $existingHash = (Get-FileHash -LiteralPath $targetZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($existingHash -eq $zipHash) {
                $needZipUpload = $false
                Write-Host "Server already has identical archive $versionedZipName; skipping upload." -ForegroundColor Gray
            }
        }
    }

    if ($needZipUpload) {
        $zipMb = [math]::Round($zipLength / 1MB, 1)
        Write-Host "Uploading $versionedZipName ($zipMb MB) to $targetPayloadDir..." -ForegroundColor Yellow
        Copy-FileAtomically -SourcePath $stageZipPath -DestinationPath $targetZipPath
    }

    Write-Host "Updating server manifest ($buildId)..." -ForegroundColor Yellow
    Write-Utf8NoBomAtomically -Path $targetManifestPath -Content $manifestJson

    if (Test-Path -LiteralPath $companyDefaultsSrc) {
        $targetCompanyDefaults = Join-Path $targetPayloadDir "company-defaults.json"
        if ($OverwriteCompanyDefaults -or -not (Test-Path -LiteralPath $targetCompanyDefaults)) {
            Write-Host "Publishing company-defaults.json to $targetPayloadDir..." -ForegroundColor Yellow
            Copy-FileAtomically -SourcePath $companyDefaultsSrc -DestinationPath $targetCompanyDefaults
        } else {
            Write-Host "Keeping existing server company-defaults.json (use -OverwriteCompanyDefaults to replace)." -ForegroundColor Gray
        }
    }
    if (Test-Path -LiteralPath $setupScriptSrc) {
        Write-Host "Publishing setup-coworker.ps1 to $TargetDir..." -ForegroundColor Yellow
        Copy-FileAtomically -SourcePath $setupScriptSrc -DestinationPath (Join-Path $TargetDir "setup-coworker.ps1")
    }
    if (Test-Path -LiteralPath $setupCmdSrc) {
        Write-Host "Publishing Setup Coworker PC.cmd to $TargetDir..." -ForegroundColor Yellow
        Copy-FileAtomically -SourcePath $setupCmdSrc -DestinationPath (Join-Path $TargetDir "Setup Coworker PC.cmd")
    }

    $needLauncherCopy = $true
    if (Test-Path -LiteralPath $targetLauncherExe) {
        $srcLauncherHash = (Get-FileHash -LiteralPath $stageLauncherExe -Algorithm SHA256).Hash
        $dstLauncherHash = (Get-FileHash -LiteralPath $targetLauncherExe -Algorithm SHA256).Hash
        if ($srcLauncherHash -eq $dstLauncherHash) {
            $needLauncherCopy = $false
            Write-Host "Server launcher ACIES Scheduler.exe is already up to date." -ForegroundColor Gray
        }
    }

    if ($needLauncherCopy) {
        Write-Host "Updating launcher at $targetLauncherExe..." -ForegroundColor Yellow
        try {
            Copy-FileAtomically -SourcePath $stageLauncherExe -DestinationPath $targetLauncherExe
        } catch {
            if (Test-Path -LiteralPath $targetLauncherExe) {
                Write-Warning "Could not overwrite $targetLauncherExe (it may currently be running), but the payload manifest was updated so existing launchers will still receive $buildId. Error: $_"
            } else {
                throw
            }
        }
    }

    if ($KeepOldBuilds -lt 1) { $KeepOldBuilds = 1 }
    $existingZips = @(
        Get-ChildItem -LiteralPath $targetPayloadDir -Filter "acies-scheduler-*.zip" -File -Force |
            Where-Object { $_.Name -ne $versionedZipName } |
            Sort-Object LastWriteTimeUtc -Descending
    )
    $extraCount = $KeepOldBuilds - 1
    if ($existingZips.Count -gt $extraCount) {
        $toRemove = $existingZips | Select-Object -Skip $extraCount
        foreach ($oldZip in $toRemove) {
            try {
                Remove-Item -LiteralPath $oldZip.FullName -Force
                Write-Host "Removed old archive: $($oldZip.Name)" -ForegroundColor Gray
            } catch {
                Write-Warning "Could not remove old archive $($oldZip.Name) (likely in use): $_"
            }
        }
    }

    Write-Host "`nServer publish complete!" -ForegroundColor Green
    Write-Host "  Coworkers launch: $targetLauncherExe" -ForegroundColor Cyan
    Write-Host "  Active build:     $buildId" -ForegroundColor Gray
} catch {
    Write-Error $_
    exit 1
}
