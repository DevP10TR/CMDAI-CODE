param(
    [switch]$Local,
    # Which part to install: cli (terminal app), web (Rust web UI) or all.
    # Installed components are skipped - this never reinstalls what is present.
    [ValidateSet("cli", "web", "all")]
    [string]$Component = "all",
    # Release channel: main (stable) or demo (beta).
    [ValidateSet("main", "demo")]
    [string]$Channel = "main"
)

# Channel -> branch map per component (mirrors cmdai.core.components).
$BranchCli = $Channel
# The web UI lives on one dedicated branch holding only the web code.
$BranchWeb = "web"
$ZipBase   = "https://github.com/DevP10TR/CMDAI-CODE/archive/refs/heads"

function Test-WebBuilt {
    param([string]$Dir)
    $exe = Join-Path $Dir "web\target\release\cmdai-web.exe"
    return (Test-Path $exe)
}

function Install-WebComponent {
    param([string]$Dir, [string]$Branch)
    if (Test-WebBuilt -Dir $Dir) {
        Write-Host "  [=] Web UI already installed - skipping."
        return $true
    }
    Write-Host "  [>] Installing Web UI ($Branch)..."
    $cargo = Get-Command cargo -ErrorAction SilentlyContinue
    if (-not $cargo) {
        Write-Host "  [!] Rust/cargo not found. Install Rust to build the Web UI," -ForegroundColor Yellow
        Write-Host "      or run: cmdai code --web  (it prints the exact command)." -ForegroundColor Yellow
        return $false
    }
    # The web branch holds only the web code: pull it into web/, leaving the
    # rest of the working tree (the CLI) untouched.
    & git -C $Dir fetch origin $Branch --quiet 2>$null
    & git -C $Dir checkout "origin/$Branch" -- web 2>$null
    $manifest = Join-Path $Dir "web\Cargo.toml"
    & cargo build --release --locked --manifest-path $manifest
    return (Test-WebBuilt -Dir $Dir)
}

$ErrorActionPreference = "Stop"

# Force UTF-8 console output
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
} catch {}
$OutputEncoding = [System.Text.Encoding]::UTF8

# ANSI colors
$ESC = [char]27
$C_LOGO  = "$ESC[97m$ESC[38;2;255;255;255m"  # Bright White (#ffffff)
$C_FILL  = "$ESC[94m$ESC[38;2;88;166;255m"   # Bright Blue (#58a6ff)
$C_EMPTY = "$ESC[90m$ESC[38;2;72;79;88m"     # Dark Gray (#484f58)
$C_PCT   = "$ESC[97m$ESC[38;2;255;255;255m"  # Bright White (#ffffff)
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

$script:FirstRender = $true

function Render-Progress {
    param([int]$Percent)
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
    $l2 = "${C_LOGO}" + ($G_B * 2) + $G_TL + ($G_H * 3) + $G_BR + "   " + ($G_B * 2) + $G_TL + ($G_H * 3) + $G_BR + "${C_RESET}"
    $l3 = "${C_LOGO}" + ($G_B * 2) + $G_V + "       " + ($G_B * 2) + $G_V + "${C_RESET}        $barLine"
    $l4 = "${C_LOGO}" + $G_BL + ($G_B * 5) + $G_TR + "   " + $G_BL + ($G_B * 5) + $G_TR + "${C_RESET}"
    $l5 = " ${C_LOGO}" + $G_BL + ($G_H * 4) + $G_BR + "    " + $G_BL + ($G_H * 4) + $G_BR + "${C_RESET}"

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
}

# 1. Check Python
$pyCmd = $null
foreach ($cmd in @("python", "py")) {
    try {
        $ver = & $cmd -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver) {
            $parts = $ver.Split('.')
            if ([int]$parts[0] -ge 3 -and [int]$parts[1] -ge 10) {
                $pyCmd = $cmd
                break
            }
        }
    } catch {}
}

if (-not $pyCmd) {
    Write-Host ""
    Write-Host "Error: Python 3.10 or newer is required." -ForegroundColor Red
    Write-Host "Install Python from https://www.python.org/downloads/ and check 'Add Python to PATH'." -ForegroundColor Yellow
    exit 1
}

Render-Progress -Percent 5

# Target directory
if ($Local) {
    $installDir = $PSScriptRoot
} else {
    $installDir = Join-Path $env:LOCALAPPDATA "cmdai-code"
    if (-not (Test-Path $installDir)) {
        New-Item -ItemType Directory -Path $installDir -Force | Out-Null
    }

    Render-Progress -Percent 20

    # Download the ZIP for the selected channel branch
    $zipUrl = "$ZipBase/$BranchCli.zip"
    $zipFile = Join-Path $env:TEMP "cmdai-$BranchCli.zip"

    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $zipUrl -OutFile $zipFile -UseBasicParsing

    Render-Progress -Percent 45

    # Extract ZIP
    $extractTemp = Join-Path $env:TEMP "cmdai-extract-$([System.Guid]::NewGuid().ToString('N'))"
    Expand-Archive -Path $zipFile -DestinationPath $extractTemp -Force
    Remove-Item -Path $zipFile -Force -ErrorAction SilentlyContinue

    $extractedFolder = Get-ChildItem -Path $extractTemp | Where-Object { $_.PSIsContainer } | Select-Object -First 1
    if ($extractedFolder) {
        Copy-Item -Path "$($extractedFolder.FullName)\*" -Destination $installDir -Recurse -Force
    }
    Remove-Item -Path $extractTemp -Recurse -Force -ErrorAction SilentlyContinue
}

Render-Progress -Percent 60

# 2. Virtual environment setup
$venvDir = Join-Path $installDir ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"

if (-not (Test-Path $venvPython)) {
    & $pyCmd -m venv $venvDir 2>$null
}

if (-not (Test-Path $venvPython)) {
    Write-Host ""
    Write-Host "Error: could not create a Python environment in $venvDir." -ForegroundColor Red
    exit 1
}

Render-Progress -Percent 75

# 3. Install dependencies: exact versions, each file checked against its SHA-256
$lockFile = Join-Path $installDir "requirements.lock"
if (-not (Test-Path $lockFile)) {
    Write-Host ""
    Write-Host "Error: requirements.lock is missing in $installDir. Nothing more was installed." -ForegroundColor Red
    exit 1
}
& $venvPython -m pip install --require-hashes -r $lockFile --quiet --disable-pip-version-check
if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "Error: installing the dependencies failed (see above). CMDAI CODE is not ready to use." -ForegroundColor Red
    exit 1
}
# Voice dictation is optional
$voiceNote = $null
$voiceFile = Join-Path $installDir "requirements-voice.lock"
if (Test-Path $voiceFile) {
    & $venvPython -m pip install --require-hashes -r $voiceFile --quiet --disable-pip-version-check 2>$null
    if ($LASTEXITCODE -ne 0) { $voiceNote = "Voice dictation is not available on this system. Everything else works." }
}

Render-Progress -Percent 80

# 3b. Bash for the agent's commands (skipped when Git Bash is already there)
$bashNote = $null
& $venvPython (Join-Path $installDir "cmdai.py") --install-bash | Out-Null
if ($LASTEXITCODE -ne 0) { $bashNote = "Bash was not installed, so the agent cannot run commands yet. Run: cmdai code --install-bash" }

Render-Progress -Percent 88

# 4. Create directories & default config
foreach ($dir in @("models", "logs", "cache", "app\sessions")) {
    $targetPath = Join-Path $installDir $dir
    if (-not (Test-Path $targetPath)) {
        New-Item -ItemType Directory -Path $targetPath -Force | Out-Null
    }
}

$cfgFile = Join-Path $installDir "config.json"
$cfgExample = Join-Path $installDir "config.example.json"
if (-not (Test-Path $cfgFile) -and (Test-Path $cfgExample)) {
    Copy-Item -Path $cfgExample -Destination $cfgFile -Force
}

# 4b. Web UI component (only when missing)
if ($Component -eq "web" -or $Component -eq "all") {
    Install-WebComponent -Dir $installDir -Branch $BranchWeb | Out-Null
}

Render-Progress -Percent 100
Start-Sleep -Milliseconds 350

# 5. The `cmdai` command. PATH is changed only after a yes.
# For unattended installs set CMDAI_ADD_TO_PATH to yes or no.
$binDir = Join-Path $installDir "bin"
if (-not $Local) {
    if (-not (Test-Path $binDir)) {
        New-Item -ItemType Directory -Path $binDir -Force | Out-Null
    }
    $cmdaiCmd = Join-Path $binDir "cmdai.cmd"
    $cmdaiContent = "@echo off`r`n`"$installDir\cmdai code.bat`" %*"
    [System.IO.File]::WriteAllText($cmdaiCmd, $cmdaiContent, [System.Text.Encoding]::ASCII)
}

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$onPath = (-not $Local) -and (($userPath -split ";") -contains $binDir)
if (-not $onPath) {
    $answer = $env:CMDAI_ADD_TO_PATH
    if (-not $answer) {
        Write-Host ""
        Write-Host "  To run 'cmdai' in any terminal, its folder has to be on your user PATH."
        try { $answer = Read-Host "  Add it to PATH? [y/N]" } catch { $answer = "n" }
    }
    if ("$answer".Trim() -match "^(y|yes|t|tak)$") {
        if ($Local) {
            & $venvPython (Join-Path $installDir "cmdai.py") --install-launcher
        } else {
            $newPath = if ($userPath) { "$binDir;$userPath" } else { $binDir }
            [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
            $env:Path = "$binDir;$env:Path"
        }
        $onPath = $true
    }
}

# 6. Done. Nothing starts by itself.
Write-Host ""
Write-Host "  CMDAI CODE is installed in $installDir"
if ($bashNote) { Write-Host "  $bashNote" -ForegroundColor Yellow }
if ($voiceNote) { Write-Host "  $voiceNote" -ForegroundColor Yellow }
if ($onPath) {
    Write-Host "  Open a new terminal in your project and run: cmdai code"
} else {
    Write-Host "  PATH was not changed. Start it with:"
    Write-Host "    & `"$installDir\cmdai code.bat`""
}
Write-Host ""
