function Get-NativeVersion([string]$Value) {
    if ($Value -cmatch '^(?:omp(?:/|\s+))?v?((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?)(?:\s|$)') {
        $version = $Matches[1]
        if ($version.Contains('-')) {
            foreach ($part in ($version -split '-', 2)[1].Split('.')) {
                if ($part -match '^0\d+$') { return $null }
            }
        }
        return $version
    }
    return $null
}
function Compare-NativeVersion([string]$A, [string]$B) {
    $left = $A -split '-', 2; $right = $B -split '-', 2
    $core = ([version]$left[0]).CompareTo([version]$right[0])
    if ($core -ne 0) { return $core }
    if ($left.Count -eq 1 -and $right.Count -eq 1) { return 0 }
    if ($left.Count -eq 1) { return 1 }; if ($right.Count -eq 1) { return -1 }
    $x = $left[1].Split('.'); $y = $right[1].Split('.')
    for ($i = 0; $i -lt [Math]::Min($x.Count, $y.Count); $i++) {
        if ($x[$i] -ceq $y[$i]) { continue }
        $xn = $x[$i] -match '^\d+$'; $yn = $y[$i] -match '^\d+$'
        if ($xn -and $yn) { return ([decimal]$x[$i]).CompareTo([decimal]$y[$i]) }
        if ($xn -ne $yn) { if ($xn) { return -1 }; return 1 }
        return [string]::CompareOrdinal($x[$i], $y[$i])
    }
    return $x.Count.CompareTo($y.Count)
}
function Get-InstalledNativeVersion([string]$Exe) {
    try {
        $value = @(& $Exe --version 2>$null) -join "`n"
        if ($LASTEXITCODE -ne 0) { return $null }
        return Get-NativeVersion $value
    } catch { return $null }
}
