# Check the small official channel pointer before downloading the native installer.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'install-native-state.ps1')
$binDir = if ($env:GROK_BIN_DIR) { $env:GROK_BIN_DIR } else { Join-Path $env:USERPROFILE '.grok\bin' }
if (@($env:PATH -split ';') -notcontains $binDir) { $env:PATH = $binDir + ';' + $env:PATH }
$channel = if ($env:GROK_CHANNEL) { $env:GROK_CHANNEL } else { 'stable' }
if ($channel -cnotmatch '^(stable|alpha|enterprise)$') { throw "Invalid GROK_CHANNEL: $channel" }
$target = $env:GROK_VERSION
if (-not $target) {
    foreach ($base in @('https://x.ai/cli', 'https://storage.googleapis.com/grok-build-public-artifacts/cli')) {
        try {
            $target = ([string](Invoke-RestMethod "$base/$channel" -TimeoutSec 30 -ErrorAction Stop)).Trim()
            if ($target) { break }
        } catch { $target = $null }
    }
}
if ($target -cnotmatch '^\d+\.\d+\.\d+(-[A-Za-z0-9._]+)?$') { throw 'Cannot resolve a valid Grok target version; skipping install' }
$exe = Join-Path $binDir 'grok.exe'
if (Test-Path -LiteralPath $exe -PathType Leaf) {
    try {
        $output = @(& $exe --version 2>$null)
        $exitCode = $LASTEXITCODE
        $version = [regex]::Match(($output -join "`n"), '(?m)^(?:grok\s+)?v?(\d+\.\d+\.\d+(?:-[A-Za-z0-9._]+)?)(?:\s|$)').Groups[1].Value
        if ($exitCode -eq 0 -and $version -and (Compare-NativeVersion $version $target) -ge 0) {
            Write-Host "  Grok $version already installed; skipping download"
            return
        }
    } catch { } # A broken executable should be repaired by the official installer.
}
$installer = Join-Path ([IO.Path]::GetTempPath()) ('grok-install-' + [guid]::NewGuid() + '.ps1')
try {
    Invoke-WebRequest 'https://x.ai/cli/install.ps1' -OutFile $installer -UseBasicParsing -ErrorAction Stop
    & powershell -NoProfile -ExecutionPolicy Bypass -File $installer -Version $target
    if ($LASTEXITCODE -ne 0) { throw 'Grok Build native installer failed' }
} finally {
    Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
}
