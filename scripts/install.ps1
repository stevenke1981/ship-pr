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

function Get-Manifest([string]$Root) {
    $full = (Resolve-Path -LiteralPath $Root).ProviderPath.TrimEnd('\')
    foreach ($i in $items) {
        $entry = Join-Path $full $i
        if (-not (Test-Path -LiteralPath $entry)) {
            throw "Missing required package item: $entry"
        }
        $files = if (Test-Path -LiteralPath $entry -PathType Container) {
            Get-ChildItem -LiteralPath $entry -Recurse -File
        } else {
            @(Get-Item -LiteralPath $entry)
        }
        foreach ($f in $files) {
            $rel = $f.FullName.Substring($full.Length + 1)
            if (Test-ExcludedPath $rel) { continue }
            '{0} {1}' -f (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash, $rel
        }
    }
}

function Copy-FilteredItem([string]$SrcRoot, [string]$DestRoot, [string]$ItemName) {
    $srcItem = Join-Path $SrcRoot $ItemName
    if (Test-Path -LiteralPath $srcItem -PathType Leaf) {
        Copy-Item -LiteralPath $srcItem -Destination (Join-Path $DestRoot $ItemName)
        return
    }
    $fullSrc = (Resolve-Path -LiteralPath $SrcRoot).ProviderPath.TrimEnd('\')
    foreach ($f in (Get-ChildItem -LiteralPath $srcItem -Recurse -File)) {
        $rel = $f.FullName.Substring($fullSrc.Length + 1)
        if (Test-ExcludedPath $rel) { continue }
        $targetFile = Join-Path $DestRoot $rel
        [void](New-Item -ItemType Directory -Force -Path (Split-Path -Parent $targetFile))
        Copy-Item -LiteralPath $f.FullName -Destination $targetFile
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
