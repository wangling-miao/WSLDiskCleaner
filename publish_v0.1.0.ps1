param(
    [string]$RepoName = "WSLDiskCleaner",
    [ValidateSet("public", "private")]
    [string]$Visibility = "public",
    [string]$Tag = "v0.1.0"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

function Assert-Command($Name) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Command not found: $Name"
    }
}

Assert-Command git
Assert-Command gh

try {
    gh auth status | Out-Null
} catch {
    throw "GitHub CLI is not authenticated. Run: gh auth login"
}

$Owner = (gh api user --jq ".login").Trim()
if ([string]::IsNullOrWhiteSpace($Owner)) {
    throw "Cannot determine GitHub login from gh api user."
}
$RepoFullName = "$Owner/$RepoName"

Write-Host "Repository: $RepoFullName"
Write-Host "Visibility: $Visibility"
Write-Host "Tag: $Tag"

Write-Host "\n== Build EXE =="
& .\build_windows.ps1
if ($LASTEXITCODE -ne 0) { throw "Build failed." }

$ExeName = [string]::Concat(
    "WSL",
    [char]0x78C1,
    [char]0x76D8,
    [char]0x6E05,
    [char]0x7406,
    [char]0x5668,
    ".exe"
)
$ExePath = Join-Path $ProjectRoot (Join-Path "dist" $ExeName)
if (!(Test-Path $ExePath)) {
    throw "Release asset not found: $ExePath"
}

Write-Host "\n== Git init / commit =="
if (!(Test-Path ".git")) {
    git init
    if ($LASTEXITCODE -ne 0) { throw "git init failed." }
}

git branch -M main

git add .
$HasChanges = git status --porcelain
if ($HasChanges) {
    git commit -m "Initial release v0.1.0"
    if ($LASTEXITCODE -ne 0) { throw "git commit failed." }
} else {
    Write-Host "No changes to commit."
}

Write-Host "\n== Create or connect GitHub repo =="
$RepoExists = $false
try {
    gh repo view $RepoFullName | Out-Null
    $RepoExists = $true
} catch {
    $RepoExists = $false
}

if (-not $RepoExists) {
    if ($Visibility -eq "public") {
        gh repo create $RepoFullName --public --source . --remote origin --description "Windows desktop helper for WSL ext4.vhdx cleanup and compaction"
    } else {
        gh repo create $RepoFullName --private --source . --remote origin --description "Windows desktop helper for WSL ext4.vhdx cleanup and compaction"
    }
    if ($LASTEXITCODE -ne 0) { throw "gh repo create failed." }
} else {
    git remote remove origin 2>$null
    git remote add origin "https://github.com/$RepoFullName.git"
}

Write-Host "\n== Push main =="
git push -u origin main
if ($LASTEXITCODE -ne 0) { throw "git push failed." }

Write-Host "\n== Tag =="
$ExistingTag = git tag --list $Tag
if ($ExistingTag) {
    throw "Tag already exists locally: $Tag. Delete it manually if you want to recreate the release."
}

git tag -a $Tag -m "WSL磁盘清理器 v0.1.0"
if ($LASTEXITCODE -ne 0) { throw "git tag failed." }

git push origin $Tag
if ($LASTEXITCODE -ne 0) { throw "git push tag failed." }

Write-Host "\n== GitHub Release =="
$ReleaseExists = $false
try {
    gh release view $Tag --repo $RepoFullName | Out-Null
    $ReleaseExists = $true
} catch {
    $ReleaseExists = $false
}

if ($ReleaseExists) {
    gh release upload $Tag $ExePath --repo $RepoFullName --clobber
    if ($LASTEXITCODE -ne 0) { throw "gh release upload failed." }
} else {
    gh release create $Tag $ExePath --repo $RepoFullName --title "WSL磁盘清理器 v0.1.0" --notes-file RELEASE_NOTES.md
    if ($LASTEXITCODE -ne 0) { throw "gh release create failed." }
}

Write-Host "\nDone."
Write-Host "Repo:    https://github.com/$RepoFullName"
Write-Host "Release: https://github.com/$RepoFullName/releases/tag/$Tag"
