<#
.SYNOPSIS
    Installer for CMDAI CODE Server (standalone headless server).
.DESCRIPTION
    Works both locally inside the cloned repo and via:
    irm https://raw.githubusercontent.com/DevP10TR/CMDAI-CODE/cmdai-code-server/install.ps1 | iex
#>
param(
    [string]$InstallDir = "$env:USERPROFILE\.cmdai-code-server",
    [string]$Branch = "cmdai-code-server",
    [switch]$NoPath
)

$ErrorActionPreference = "Stop"

# Force UTF-8 console output
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
} catch {}
$OutputEncoding = [System.Text.Encoding]::UTF8

# ANSI colors (matches CMDAI CODE main installer)
$ESC = [char]27
$C_LOGO  = "$ESC[97m$ESC[38;2;255;255;255m"  # Bright White (#ffffff)
$C_FILL  = "$ESC[94m$ESC[38;2;88;166;255m"   # Bright Blue (#58a6ff)
$C_EMPTY = "$ESC[90m$ESC[38;2;72;79;88m"     # Dark Gray (#484f58)
$C_PCT   = "$ESC[97m$ESC[38;2;255;255;255m"  # Bright White (#ffffff)
$C_MUTED = "$ESC[90m$ESC[38;2;139;148;158m"  # Muted Gray (#8b949e)
$C_RESET = "$ESC[0m"

# Unicode glyphs
$G_B  = [string][char]0x2588 # █
$G_TR = [string][char]0x2557 # ╗
$G_TL = [string][char]0x2554 # ╔
$G_H  = [string][char]0x2550 # ═
$G_BR = [string][char]0x255D # ╝
$G_V  = [string][char]0x2551 # ║
$G_BL = [string][char]0x255A # ╚
$G_F  = [string][char]0x2593 # ▓ (Filled)
$G_E  = [string][char]0x2591 # ░ (Empty)

$script:StartPos = $null

function Render-Progress {
    param(
        [int]$Percent,
        [string]$Status = ""
    )
    if ($Percent -gt 100) { $Percent = 100 }
    if ($Percent -lt 0) { $Percent = 0 }

    $totalBlocks = 16
    $filledCount = [math]::Floor(($Percent * $totalBlocks) / 100)
    $emptyCount  = $totalBlocks - $filledCount

    $barFilled = ($G_F * $filledCount)
    $barEmpty  = ($G_E * $emptyCount)

    $pctStr = "{0,3}%" -f $Percent
    $barLine = "${C_FILL}${barFilled}${C_EMPTY}${barEmpty}${C_RESET}  ${C_PCT}${pctStr}${C_RESET}"

    $l1 = " ${C_LOGO}" + ($G_B * 5) + $G_TR + "    " + ($G_B * 5) + $G_TR + "${C_RESET}"
    $l2 = "${C_LOGO}" + ($G_B * 2) + $G_TL + ($G_H * 3) + $G_BR + "   " + ($G_B * 2) + $G_TL + ($G_H * 3) + $G_BR + "${C_RESET}   ${C_FILL}SERVER${C_RESET}"
    $l3 = "${C_LOGO}" + ($G_B * 2) + $G_V + "       " + ($G_B * 2) + $G_V + "${C_RESET}        $barLine"
    $l4 = "${C_LOGO}" + $G_BL + ($G_B * 5) + $G_TR + "   " + $G_BL + ($G_B * 5) + $G_TR + "${C_RESET}"
    $l5 = " ${C_LOGO}" + $G_BL + ($G_H * 4) + $G_BR + "    " + $G_BL + ($G_H * 4) + $G_BR + "${C_RESET}"
    $paddedStatus = $Status.PadRight(48)
    $l6 = "  ${C_MUTED}${paddedStatus}${C_RESET}"

    try {
        if ($Host.UI.RawUI) {
            if ($null -eq $script:StartPos) {
                Clear-Host
                $script:StartPos = $Host.UI.RawUI.CursorPosition
            } else {
                $Host.UI.RawUI.CursorPosition = $script:StartPos
            }
        }
    } catch {
        try { Clear-Host } catch {}
    }

    [Console]::WriteLine($l1)
    [Console]::WriteLine($l2)
    [Console]::WriteLine($l3)
    [Console]::WriteLine($l4)
    [Console]::WriteLine($l5)
    [Console]::WriteLine("")
    [Console]::WriteLine($l6)
}

function Invoke-Quiet {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [Parameter(Mandatory = $true)][string[]]$Args
    )
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = & $Exe @Args 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevPref
    }
    return @{
        Code   = $code
        Output = ($output | Out-String).Trim()
    }
}

# 1. Check Python 3.10+
$pyCmd = $null
foreach ($cmd in @("python", "py")) {
    try {
        $ver = & $cmd -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver) {
            $parts = $ver.Split(".")
            if ([int]$parts[0] -ge 3 -and [int]$parts[1] -ge 10) {
                $pyCmd = $cmd
                break
            }
        }
    } catch {}
}

if (-not $pyCmd) {
    Write-Host ""
    Write-Host "  Error: Python 3.10 or newer is required." -ForegroundColor Red
    Write-Host "  Install Python from https://www.python.org/downloads/ and check 'Add Python to PATH'." -ForegroundColor Yellow
    exit 1
}

Render-Progress -Percent 5 -Status "Checking environment..."

# 2. Locate local repo or clone branch cmdai-code-server
$scriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
if ($scriptDir -and (Test-Path (Join-Path $scriptDir "pyproject.toml"))) {
    $repoDir = $scriptDir
    Render-Progress -Percent 25 -Status "Using local directory..."
} else {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Write-Host ""
        Write-Host "  Error: Git is required to clone $Branch." -ForegroundColor Red
        exit 1
    }
    $repoDir = $InstallDir
    if (Test-Path (Join-Path $repoDir ".git")) {
        Render-Progress -Percent 20 -Status "Updating repository ($Branch)..."
        $r = Invoke-Quiet -Exe "git" -Args @("-C", $repoDir, "fetch", "origin", $Branch, "--quiet")
        if ($r.Code -ne 0) { Write-Host "`n$($r.Output)" -ForegroundColor Red; exit 1 }
        $r = Invoke-Quiet -Exe "git" -Args @("-C", $repoDir, "checkout", $Branch, "--quiet")
        if ($r.Code -ne 0) { Write-Host "`n$($r.Output)" -ForegroundColor Red; exit 1 }
        $r = Invoke-Quiet -Exe "git" -Args @("-C", $repoDir, "pull", "--ff-only", "origin", $Branch, "--quiet")
        if ($r.Code -ne 0) { Write-Host "`n$($r.Output)" -ForegroundColor Red; exit 1 }
    } else {
        Render-Progress -Percent 20 -Status "Downloading CMDAI CODE Server ($Branch)..."
        $r = Invoke-Quiet -Exe "git" -Args @("clone", "--branch", $Branch, "--single-branch", "--quiet", "https://github.com/DevP10TR/CMDAI-CODE.git", $repoDir)
        if ($r.Code -ne 0) { Write-Host "`n$($r.Output)" -ForegroundColor Red; exit 1 }
    }
    Render-Progress -Percent 30 -Status "Repository ready."
}

# 3. Create .venv and install lightweight server dependencies
$venvDir = Join-Path $repoDir ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$venvScripts = Join-Path $venvDir "Scripts"

if (-not (Test-Path $venvPython)) {
    Render-Progress -Percent 50 -Status "Creating virtual environment..."
    $r = Invoke-Quiet -Exe $pyCmd -Args @("-m", "venv", $venvDir)
    if ($r.Code -ne 0) {
        Write-Host ""
        Write-Host "  Failed to create virtual environment: $($r.Output)" -ForegroundColor Red
        exit 1
    }
}

Render-Progress -Percent 75 -Status "Installing server packages..."
$r = Invoke-Quiet -Exe $venvPython -Args @("-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-e", $repoDir)
if ($r.Code -ne 0) {
    Write-Host ""
    Write-Host "  pip install failed:" -ForegroundColor Red
    Write-Host "$($r.Output)" -ForegroundColor Red
    exit 1
}

# 4. Register User PATH automatically so `cmdai-code-server` works in terminal
Render-Progress -Percent 95 -Status "Configuring PATH..."
$onPath = $false
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$alreadyInPath = $userPath -and (($userPath -split ";") -contains $venvScripts)
if (-not $NoPath) {
    if (-not $alreadyInPath) {
        $newPath = if ($userPath) { "$venvScripts;$userPath" } else { $venvScripts }
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    }
    if (-not (($env:Path -split ";") -contains $venvScripts)) {
        $env:Path = "$venvScripts;$env:Path"
    }
    $onPath = $true
} else {
    $onPath = $alreadyInPath
}

Render-Progress -Percent 100 -Status "Done."

# 5. Summary (matches CMDAI CODE main installer)
Write-Host ""
Write-Host "  CMDAI CODE Server is installed in $repoDir"
if ($onPath) {
    Write-Host "  Open a new terminal and run: cmdai-code-server start"
} else {
    Write-Host "  PATH was not changed. Start it with:"
    Write-Host "    & `"$venvScripts\cmdai-code-server.exe`" start"
}
Write-Host "  Run a task:   cmdai-code-server run `"your prompt`""
Write-Host "  Update later: cmdai-code-server update"
Write-Host ""
