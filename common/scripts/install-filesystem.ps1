# Dot-source this file. Helpers return only a Boolean so callers can suppress
# freshness-dependent pruning after failed checkouts.
function Update-SkillCheckout {
    param([Parameter(Mandatory)][string]$Url, [Parameter(Mandatory)][string]$Destination, [string]$Branch)
    try {
        $entry = Get-Item -LiteralPath $Destination -Force -ErrorAction SilentlyContinue
        if ($entry) {
            if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                -not (Test-Path -LiteralPath (Join-Path $Destination '.git'))) {
                Write-Warning "Preserving checkout collision: $Destination"
                return $false
            }
            & git -C $Destination pull --ff-only --quiet 2>&1 | Out-Host
            if ($LASTEXITCODE -eq 0) { return $true }
            Write-Warning "Refresh failed; preserving checkout: $Destination"
            return $false
        }
        # An inaccessible existing path is unknown, not permission to clone over it.
        if (Test-Path -LiteralPath $Destination -ErrorAction Stop) { return $false }
        $cloneArgs = @('clone', '--depth=1', '--quiet')
        if ($Branch) { $cloneArgs += @('--branch', $Branch) }
        & git @cloneArgs $Url $Destination 2>&1 | Out-Host
        if ($LASTEXITCODE -eq 0) { return $true }
        Write-Warning "Clone failed: $Destination"
    } catch { Write-Warning "Preserving checkout ${Destination}: $_" }
    return $false
}

function Set-SkillLink {
    param([Parameter(Mandatory)][string]$Target, [Parameter(Mandatory)][string]$Path)
    try {
        $entry = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
        if ($entry) {
            if ($entry.LinkType -notin @('SymbolicLink', 'Junction')) {
                Write-Warning "Preserving existing skill collision: $Path"
                return $false
            }
            $current = @($entry.Target)[0]
            if (-not $current) { return $false }
            if (-not [IO.Path]::IsPathRooted($current)) { $current = Join-Path (Split-Path $entry.FullName -Parent) $current }
            if ([IO.Path]::GetFullPath($current).TrimEnd('\', '/') -eq [IO.Path]::GetFullPath($Target).TrimEnd('\', '/')) {
                return $true
            }
            # Nonrecursive .NET deletion removes the link itself, including dangling links.
            if ($entry.PSIsContainer) { [IO.Directory]::Delete($entry.FullName) }
            else { [IO.File]::Delete($entry.FullName) }
        } elseif (Test-Path -LiteralPath $Path -ErrorAction Stop) { return $false }
        New-Item -ItemType Junction -Path $Path -Target $Target -ErrorAction Stop | Out-Null
        return $true
    } catch { Write-Warning "Preserving skill destination ${Path}: $_"; return $false }
}
