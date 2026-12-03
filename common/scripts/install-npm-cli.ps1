# Shared npm guard; preserves unknown/partial installations.
$script:NpmInstallState = Join-Path $PSScriptRoot 'install-state.mjs'
function Test-SemverLt ($A, $B) {
    node $script:NpmInstallState less-than $A $B
    return ($LASTEXITCODE -eq 0)
}
function Install-NpmCliIfStale ($pkg, $label, [string[]]$InstallArgs = @()) {
    node $script:NpmInstallState install $pkg @InstallArgs
    if ($LASTEXITCODE -ne 0) { Write-Warning "$label inspection/install skipped or failed" }
}
function Move-LegacyNpmPackage ([string]$Package) {
    node $script:NpmInstallState migrate $Package | Out-Host
    return ($LASTEXITCODE -eq 0)
}

function Install-NpmCliIfMissing ($Package, [string[]]$InstallArgs = @()) {
    node $script:NpmInstallState missing-only $Package @InstallArgs
    if ($LASTEXITCODE -ne 0) { Write-Warning "$Package inspection/install skipped or failed" }
}
