$ErrorActionPreference = "Stop"

# Build script for WSL Disk Cleaner.
# Keep this file ASCII-only so Windows PowerShell 5.1 will not corrupt non-ASCII text.
# We build with an ASCII internal name, then construct the Chinese EXE filename from Unicode code points.

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

$Python = "python"
try {
    & $Python --version | Out-Null
} catch {
    $Python = "py"
}

if (!(Test-Path ".venv")) {
    & $Python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Failed to create virtual environment." }
}

. .\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "Failed to upgrade pip." }

python -m pip install --upgrade pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Failed to install PyInstaller." }

if (Test-Path "build") { Remove-Item -Recurse -Force "build" }
if (Test-Path "dist") { Remove-Item -Recurse -Force "dist" }
if (Test-Path "WSLDiskCleaner.spec") { Remove-Item -Force "WSLDiskCleaner.spec" }

python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --uac-admin `
    --name "WSLDiskCleaner" `
    "main.py"

if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

$AsciiExe = Join-Path $ProjectRoot "dist\WSLDiskCleaner.exe"

# "WSL" + "磁盘清理器" + ".exe"
$ChineseExeName = [string]::Concat(
    "WSL",
    [char]0x78C1,
    [char]0x76D8,
    [char]0x6E05,
    [char]0x7406,
    [char]0x5668,
    ".exe"
)
$ChineseExe = Join-Path (Join-Path $ProjectRoot "dist") $ChineseExeName

if (!(Test-Path $AsciiExe)) {
    throw "Build output not found: $AsciiExe"
}

if (Test-Path $ChineseExe) {
    Remove-Item -Force $ChineseExe
}

Rename-Item -Path $AsciiExe -NewName $ChineseExeName -Force

Write-Host "Build finished."
Write-Host "Output: $ChineseExe"
