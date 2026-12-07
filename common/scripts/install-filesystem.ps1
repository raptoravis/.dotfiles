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

function Register-AgySkillEntries {
    param(
        [Parameter(Mandatory)][string[]]$Paths,
        [string]$ConfigPath = (Join-Path $env:USERPROFILE '.gemini\config\skills.json')
    )
    try {
        $doc = [ordered]@{}
        $entries = [Collections.Generic.List[object]]::new()
        $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        if (Test-Path -LiteralPath $ConfigPath -PathType Leaf) {
            $raw = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 -ErrorAction Stop
            if ($raw.Trim().Length -gt 0) {
                $parsed = $raw | ConvertFrom-Json -ErrorAction Stop
                if (-not ($parsed -is [pscustomobject])) {
                    Write-Warning "Preserving non-object skills.json: $ConfigPath"
                    return $false
                }
                foreach ($prop in $parsed.PSObject.Properties) {
                    if ($prop.Name -eq 'entries') { continue }
                    $doc[$prop.Name] = $prop.Value
                }
                if ($null -ne $parsed.entries) {
                    foreach ($item in @($parsed.entries)) {
                        $entries.Add($item)
                        if ($item -and $item.path) { [void]$seen.Add(([string]$item.path).TrimEnd('\', '/')) }
                    }
                }
            }
        }
        $changed = -not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)
        foreach ($p in $Paths) {
            $norm = $p.TrimEnd('\', '/')
            if ($seen.Add($norm)) {
                $entries.Add([ordered]@{ path = $p })
                $changed = $true
            }
        }
        if (-not $changed) { return $true }
        $doc['entries'] = @($entries)
        $parent = Split-Path -Path $ConfigPath -Parent
        if ($parent) { New-Item -ItemType Directory -Force -Path $parent -ErrorAction Stop | Out-Null }
        $json = ($doc | ConvertTo-Json -Depth 6) + "`n"
        [IO.File]::WriteAllText($ConfigPath, $json, [Text.UTF8Encoding]::new($false))
        return $true
    } catch { Write-Warning "Preserving skills.json ${ConfigPath}: $_"; return $false }
}
