$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'install-native-state.ps1')
$arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
switch ($arch) { 'AMD64' { $arch = 'x86_64' }; 'ARM64' { $arch = 'arm64' }; default { Write-Warning 'OMP: unsupported architecture; skipping install'; return } }
$base = if ($env:PI_BUILD_URL) { $env:PI_BUILD_URL.TrimEnd('/') } else { 'https://build.stencil.so' }
try {
    $metadata = Invoke-RestMethod "$base/api/products/omp/latest/windows-${arch}?channel=stable" -TimeoutSec 30 -ErrorAction Stop
    $version = ([string]$metadata.build.version) -replace '^v', ''
    if ((Get-NativeVersion $version) -cne $version -or -not $version -or
        [string]$metadata.file.sha256 -cnotmatch '^[0-9a-fA-F]{64}$' -or
        -not $metadata.file.name -or [string]$metadata.download -notlike 'https://*') { throw 'Invalid metadata' }
} catch { Write-Warning "OMP: metadata unavailable or invalid; skipping install: $_"; return }
$binDir = if ($env:PI_INSTALL_DIR) { $env:PI_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'omp' }
$exe = Join-Path $binDir 'omp.exe'
if (Get-Item -LiteralPath $exe -Force -ErrorAction SilentlyContinue) {
    $installed = Get-InstalledNativeVersion $exe
    if (-not $installed) { Write-Warning 'OMP: installed version unknown; skipping install'; return }
    if ((Compare-NativeVersion $installed $version) -ge 0) { Write-Host "  OMP $installed already installed; skipping download"; return }
}
$installer = Join-Path ([IO.Path]::GetTempPath()) ('omp-install-' + [guid]::NewGuid() + '.ps1')
try {
    Invoke-WebRequest 'https://omp.sh/install.ps1' -OutFile $installer -UseBasicParsing
    & powershell -NoProfile -ExecutionPolicy Bypass -File $installer -Binary -Ref "v$version"
    if ($LASTEXITCODE -ne 0) { throw 'OMP native installer failed' }
} finally { Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue }
