[CmdletBinding()]
param(
    # Check prerequisite status without installing anything or opening URLs.
    [switch]$CheckOnly,
    # Do not launch ACIES Scheduler.exe at the end of setup.
    [switch]$NoLaunch
)

$ErrorActionPreference = "Stop"

function Refresh-SessionPath {
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($machinePath) { $parts += $machinePath }
    if ($userPath) { $parts += $userPath }
    $env:Path = ($parts -join ";")
}

function Test-DotNet8DesktopRuntime {
    $dotnetCmd = Get-Command dotnet -ErrorAction SilentlyContinue
    if ($dotnetCmd) {
        try {
            $runtimes = & $dotnetCmd.Source --list-runtimes 2>$null
            if ($runtimes | Select-String -Pattern "^Microsoft\.WindowsDesktop\.App\s+8\." -Quiet) {
                return $true
            }
        } catch {
            # Fall through to filesystem check.
        }
    }
    $sharedDir = "C:\Program Files\dotnet\shared\Microsoft.WindowsDesktop.App"
    if (Test-Path -LiteralPath $sharedDir) {
        $matches = Get-ChildItem -LiteralPath $sharedDir -Directory -Filter "8.*" -ErrorAction SilentlyContinue
        if ($matches) { return $true }
    }
    return $false
}

function Test-WebView2Runtime {
    $keys = @(
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
        "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
        "HKCU:\Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    )
    foreach ($key in $keys) {
        if (Test-Path -LiteralPath $key) {
            try {
                $pv = (Get-ItemProperty -LiteralPath $key -Name pv -ErrorAction Stop).pv
                if ($pv -and $pv -ne "0.0.0.0") { return $true }
            } catch {
                # Keep checking remaining keys.
            }
        }
    }
    return $false
}

function Test-NodeJs {
    return [bool](Get-Command node -ErrorAction SilentlyContinue)
}

function Test-ClaudeCli {
    if (Get-Command claude -ErrorAction SilentlyContinue) { return $true }
    $localClaude = Join-Path $env:USERPROFILE ".local\bin\claude.exe"
    return (Test-Path -LiteralPath $localClaude)
}

function Test-CodexCli {
    if (Get-Command codex -ErrorAction SilentlyContinue) { return $true }
    if ($env:APPDATA) {
        $npmCodex = Join-Path $env:APPDATA "npm\codex.cmd"
        if (Test-Path -LiteralPath $npmCodex) { return $true }
    }
    return $false
}

function Test-Antigravity {
    if (Get-Command agy -ErrorAction SilentlyContinue) { return $true }
    if ($env:LOCALAPPDATA) {
        $agyApp = Join-Path $env:LOCALAPPDATA "Programs\Antigravity\Antigravity.exe"
        if (Test-Path -LiteralPath $agyApp) { return $true }
    }
    return $false
}

function Test-AutoCad {
    $roots = @("C:\Program Files\Autodesk", "C:\Program Files (x86)\Autodesk")
    foreach ($root in $roots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        $hit = Get-ChildItem -LiteralPath $root -Filter "accoreconsole.exe" -Recurse -Depth 2 -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    return $null
}

function Test-OfficeApp {
    param([Parameter(Mandatory = $true)][string]$ExeName)
    $appPathKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\$ExeName"
    if (Test-Path -LiteralPath $appPathKey) { return $true }
    return [bool](Get-Command $ExeName -ErrorAction SilentlyContinue)
}

function Install-WingetPackage {
    param(
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][string]$PackageId
    )
    Write-Host "Installing $Label ($PackageId)..." -ForegroundColor Yellow
    & winget install --id $PackageId --exact --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "winget returned exit code $LASTEXITCODE while installing $Label."
        return $false
    }
    Refresh-SessionPath
    return $true
}

Write-Host "===============================================" -ForegroundColor Cyan
Write-Host "  ACIES Scheduler - Coworker PC Setup" -ForegroundColor Cyan
Write-Host "===============================================" -ForegroundColor Cyan
if ($CheckOnly) {
    Write-Host "(Check-only mode: no packages will be installed.)`n" -ForegroundColor Gray
}

$hasWinget = [bool](Get-Command winget -ErrorAction SilentlyContinue)
if (-not $hasWinget -and -not $CheckOnly) {
    Write-Warning "winget (App Installer) was not found. Install 'App Installer' from Microsoft Store to enable automatic installs."
}

$results = New-Object System.Collections.Generic.List[object]

function Add-Result {
    param([string]$Item, [string]$Status, [string]$Notes)
    $results.Add([pscustomobject]@{
        Prerequisite = $Item
        Status       = $Status
        Notes        = $Notes
    }) | Out-Null
}

# 1. .NET 8 Desktop Runtime (required for bundled AciesPdfEditor.App.exe)
if (Test-DotNet8DesktopRuntime) {
    Add-Result ".NET 8 Desktop Runtime" "Already Installed" "Required for Submittal/RFI PDF Editor"
} elseif ($CheckOnly) {
    Add-Result ".NET 8 Desktop Runtime" "Missing" "Install via: winget install Microsoft.DotNet.DesktopRuntime.8"
} elseif ($hasWinget) {
    $null = Install-WingetPackage -Label ".NET 8 Desktop Runtime" -PackageId "Microsoft.DotNet.DesktopRuntime.8"
    if (Test-DotNet8DesktopRuntime) {
        Add-Result ".NET 8 Desktop Runtime" "Installed" "Ready for Submittal/RFI PDF Editor"
    } else {
        Add-Result ".NET 8 Desktop Runtime" "Action Needed" "Restart terminal or install Microsoft.DotNet.DesktopRuntime.8"
    }
} else {
    Add-Result ".NET 8 Desktop Runtime" "Action Needed" "Missing winget; install .NET 8 Desktop Runtime manually"
}

# 2. WebView2 Runtime (required for desktop UI on older Win10 PCs)
if (Test-WebView2Runtime) {
    Add-Result "Edge WebView2 Runtime" "Already Installed" "Required for ACIES desktop window"
} elseif ($CheckOnly) {
    Add-Result "Edge WebView2 Runtime" "Missing" "Install via: winget install Microsoft.EdgeWebView2Runtime"
} elseif ($hasWinget) {
    $null = Install-WingetPackage -Label "Microsoft Edge WebView2 Runtime" -PackageId "Microsoft.EdgeWebView2Runtime"
    if (Test-WebView2Runtime) {
        Add-Result "Edge WebView2 Runtime" "Installed" "Ready for ACIES desktop window"
    } else {
        Add-Result "Edge WebView2 Runtime" "Action Needed" "Install WebView2 Evergreen Runtime manually"
    }
} else {
    Add-Result "Edge WebView2 Runtime" "Action Needed" "Missing winget; install WebView2 Runtime manually"
}

# 3. Node.js LTS (required for Codex CLI)
if (Test-NodeJs) {
    Add-Result "Node.js LTS" "Already Installed" "Required for Codex CLI"
} elseif ($CheckOnly) {
    Add-Result "Node.js LTS" "Missing" "Install via: winget install OpenJS.NodeJS.LTS"
} elseif ($hasWinget) {
    $null = Install-WingetPackage -Label "Node.js LTS" -PackageId "OpenJS.NodeJS.LTS"
    if (Test-NodeJs) {
        Add-Result "Node.js LTS" "Installed" "Ready for Codex CLI"
    } else {
        Add-Result "Node.js LTS" "Action Needed" "Restart terminal so node/npm are on PATH"
    }
} else {
    Add-Result "Node.js LTS" "Action Needed" "Missing winget; install Node.js LTS manually"
}

# 4. Claude Code CLI
if (Test-ClaudeCli) {
    Add-Result "Claude Code CLI" "Already Installed" "Sign in inside AI & Workflow Integrations"
} elseif ($CheckOnly) {
    Add-Result "Claude Code CLI" "Missing" "Optional: winget install Anthropic.ClaudeCode"
} elseif ($hasWinget) {
    $null = Install-WingetPackage -Label "Claude Code CLI" -PackageId "Anthropic.ClaudeCode"
    if (Test-ClaudeCli) {
        Add-Result "Claude Code CLI" "Installed" "Sign in inside AI & Workflow Integrations"
    } else {
        Add-Result "Claude Code CLI" "Action Needed" "Restart terminal or run: winget install Anthropic.ClaudeCode"
    }
} else {
    Add-Result "Claude Code CLI" "Action Needed" "Missing winget; install Anthropic.ClaudeCode manually"
}

# 5. Codex CLI (via npm)
if (Test-CodexCli) {
    Add-Result "Codex CLI" "Already Installed" "Sign in inside AI & Workflow Integrations"
} elseif ($CheckOnly) {
    Add-Result "Codex CLI" "Missing" "Optional: npm install -g @openai/codex"
} elseif (Get-Command npm -ErrorAction SilentlyContinue) {
    Write-Host "Installing Codex CLI (@openai/codex)..." -ForegroundColor Yellow
    & npm install -g @openai/codex
    Refresh-SessionPath
    if (Test-CodexCli) {
        Add-Result "Codex CLI" "Installed" "Sign in inside AI & Workflow Integrations"
    } else {
        Add-Result "Codex CLI" "Action Needed" "Restart terminal or run: npm install -g @openai/codex"
    }
} else {
    Add-Result "Codex CLI" "Action Needed" "npm not yet on PATH; reopen script after installing Node.js"
}

# 6. Antigravity (optional manual download)
if (Test-Antigravity) {
    Add-Result "Antigravity" "Already Installed" "Optional AI agent"
} elseif ($CheckOnly) {
    Add-Result "Antigravity" "Missing" "Optional: https://antigravity.google/"
} else {
    Write-Host "`nAntigravity is optional (download: https://antigravity.google/)." -ForegroundColor Gray
    $openAgy = Read-Host "Open https://antigravity.google/ in your browser? [y/N]"
    if ($openAgy -match "^[Yy]") {
        Start-Process "https://antigravity.google/"
    }
    Add-Result "Antigravity" "Optional" "Download at https://antigravity.google/"
}

# Informational checks for desktop engineering software
$acad = Test-AutoCad
Add-Result "AutoCAD (accoreconsole)" ($(if ($acad) { "Detected" } else { "Not Found" })) ($(if ($acad) { $acad } else { "Needed for CAD automation tools" }))
Add-Result "Microsoft Excel" ($(if (Test-OfficeApp "EXCEL.EXE") { "Detected" } else { "Not Found" })) "Needed for timesheet/expense PDF export"
Add-Result "Classic Outlook" ($(if (Test-OfficeApp "OUTLOOK.EXE") { "Detected" } else { "Not Found" })) "Needed for desktop Outlook inbox scan"

Write-Host "`n=== Setup Summary ===" -ForegroundColor Cyan
$results | Format-Table -AutoSize

Write-Host "Next steps inside ACIES Scheduler:" -ForegroundColor Green
Write-Host "  1. Open Settings and enter your own Gemini API key (each user uses their own key)."
Write-Host "  2. Open AI Assistant -> AI & Workflow Integrations to sign into Claude Code / Codex CLI / Antigravity once."

$launcherExe = Join-Path $PSScriptRoot "ACIES Scheduler.exe"
if (-not $NoLaunch -and (Test-Path -LiteralPath $launcherExe)) {
    Write-Host "`nLaunching ACIES Scheduler..." -ForegroundColor Cyan
    Start-Process -FilePath $launcherExe -WorkingDirectory $PSScriptRoot
}
