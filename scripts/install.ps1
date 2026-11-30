<#
.SYNOPSIS
  Install the ship-pr skill for Claude Code, Codex, Antigravity (agy), and shared Agents (Gemini CLI).
.EXAMPLE
  pwsh -NoProfile -File scripts\install.ps1 -Agent all -DryRun
  pwsh -NoProfile -File scripts\install.ps1 -Agent claude,codex,agy
#>
[CmdletBinding()]
param(
    [string]$Agent = 'all',
    [string]$HomePath = $env:USERPROFILE,
    [switch]$DryRun
)
Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$name = 'ship-pr'
$source = Split-Path -Parent $PSScriptRoot
$items = 'SKILL.md', 'LICENSE', 'agents', 'assets', 'references', 'scripts'
$targets = [ordered]@{
    claude = Join-Path $HomePath '.claude\skills'
    codex  = Join-Path $HomePath '.codex\skills'
    agy    = Join-Path $HomePath '.gemini\config\skills'
    agents = Join-Path $HomePath '.agents\skills'
}

$wanted = @(if ($Agent -eq 'all') {
    $targets.Keys
} else {
    $Agent -split ',' | ForEach-Object { $_.Trim().ToLower() } | Where-Object { $_ -ne '' }
})
if ($wanted.Count -eq 0) {
    Write-Output "ERROR: -Agent cannot be empty. Use: $(@($targets.Keys) -join ', ') or all"
    exit 2
}
foreach ($w in $wanted) {
    if (-not $targets.Contains($w)) {
        Write-Output "ERROR: unknown agent '$w'. Use: $(@($targets.Keys) -join ', ') or all"
        exit 2
    }
}

function Test-ExcludedPath([string]$RelPath) {
    $norm = $RelPath.Replace('\', '/')
    if ($norm -match '(^|/)__pycache__(/|$)') { return $true }
    if ($norm -match '\.py[cod]$') { return $true }
    return $false
}

function Get-FilteredRelativeFiles([string]$RootDir, [string]$RelPath) {
    $fullPath = Join-Path $RootDir $RelPath
    if (-not (Test-Path -LiteralPath $fullPath)) {
        throw "Missing required package item: $fullPath"
    }
    $item = Get-Item -LiteralPath $fullPath
    if (-not $item.PSIsContainer) {
        if (-not (Test-ExcludedPath $RelPath)) {
            return @($RelPath)
        }
        return @()
    }
    $results = @()
    foreach ($child in (Get-ChildItem -LiteralPath $fullPath -Force)) {
        $childRel = Join-Path $RelPath $child.Name
        if (Test-ExcludedPath $childRel) { continue }
        if ($child.PSIsContainer) {
            $results += @(Get-FilteredRelativeFiles -RootDir $RootDir -RelPath $childRel)
        } else {
            $results += $childRel
        }
    }
    return $results
}

function Get-Sha256Hex([string]$Path) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($Path)
        try {
            return ([System.BitConverter]::ToString($sha.ComputeHash($stream))).Replace('-', '')
        } finally {
            $stream.Dispose()
        }
    } finally {
        $sha.Dispose()
    }
}

function Get-Manifest([string]$Root) {
    foreach ($i in $items) {
        foreach ($rel in @(Get-FilteredRelativeFiles -RootDir $Root -RelPath $i)) {
            $fullFile = Join-Path $Root $rel
            '{0} {1}' -f (Get-Sha256Hex -Path $fullFile), $rel
        }
    }
}

function Copy-FilteredItem([string]$SrcRoot, [string]$DestRoot, [string]$ItemName) {
    foreach ($rel in @(Get-FilteredRelativeFiles -RootDir $SrcRoot -RelPath $ItemName)) {
        $srcFile = Join-Path $SrcRoot $rel
        $targetFile = Join-Path $DestRoot $rel
        [void](New-Item -ItemType Directory -Force -Path (Split-Path -Parent $targetFile))
        Copy-Item -LiteralPath $srcFile -Destination $targetFile
    }
}

$expected = @(Get-Manifest $source | Sort-Object)
foreach ($w in $wanted) {
    $dest = Join-Path $targets[$w] $name
    if ([System.IO.Path]::GetFullPath($dest).TrimEnd('\') -eq [System.IO.Path]::GetFullPath($source).TrimEnd('\')) {
        Write-Output "[$w] running from the installed copy; skipped"
        continue
    }
    $exists = Test-Path -LiteralPath $dest
    if ($exists) {
        $item = Get-Item -LiteralPath $dest -Force
        if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            Write-Output "ERROR: [$w] $dest is a link; remove it yourself first"
            exit 1
        }
        # Replacing a git clone could hide commits, so leave that decision to the owner.
        if (Test-Path -LiteralPath (Join-Path $dest '.git')) {
            Write-Output "ERROR: [$w] $dest is a git clone; use git pull there"
            exit 1
        }
    }
    if ($DryRun) {
        $verb = if ($exists) { 'replace (with backup)' } else { 'create' }
        Write-Output "[$w] would $verb $dest"
        continue
    }
    [void](New-Item -ItemType Directory -Force -Path $targets[$w])
    if ($exists) {
        # Backups live outside every skills directory so no agent loads them twice.
        $backup = Join-Path $HomePath ".agents\skill-backups\$name-$w-$(Get-Date -Format 'yyyyMMdd-HHmmss-fff')"
        [void](New-Item -ItemType Directory -Force -Path (Split-Path -Parent $backup))
        Move-Item -LiteralPath $dest -Destination $backup
        Write-Output "[$w] backup: $backup"
    }
    [void](New-Item -ItemType Directory -Path $dest)
    foreach ($i in $items) {
        Copy-FilteredItem -SrcRoot $source -DestRoot $dest -ItemName $i
    }
    $actual = @(Get-Manifest $dest | Sort-Object)
    if (Compare-Object $expected $actual) {
        Write-Output "ERROR: [$w] verification failed: $dest"
        exit 1
    }
    Write-Output "[$w] installed and verified ($($expected.Count) files): $dest"
}
exit 0
