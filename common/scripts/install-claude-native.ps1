param([string]$Target = $(if ($env:CLAUDE_TARGET) { $env:CLAUDE_TARGET } else { 'latest' }))
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'install-native-state.ps1')
$installer = Join-Path ([IO.Path]::GetTempPath()) ('claude-install-' + [guid]::NewGuid() + '.ps1')
$nativeExe = Join-Path $env:USERPROFILE '.local\bin\claude.exe'
$backup = $installer + '.exe'
$arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
switch ($arch) { 'AMD64' { $arch = 'x64' }; 'ARM64' { $arch = 'arm64' }; default { Write-Warning 'Claude: unsupported architecture; skipping install'; return } }
try {
    if ($Target -in @('latest', 'stable')) {
        $Target = ([string](Invoke-RestMethod "https://downloads.claude.ai/claude-code-releases/$Target" -TimeoutSec 30 -ErrorAction Stop)).Trim()
    }
    if (-not $Target -or (Get-NativeVersion $Target) -cne $Target) { throw 'Invalid version' }
    $manifest = Invoke-RestMethod "https://downloads.claude.ai/claude-code-releases/$Target/manifest.json" -TimeoutSec 30 -ErrorAction Stop
    $platform = $manifest.platforms."win32-$arch"
    if ([string]$platform.checksum -cnotmatch '^[0-9a-fA-F]{64}$' -or -not $platform.binary -or
        [string]$platform.size -notmatch '^[1-9][0-9]*$') { throw 'Invalid manifest' }
} catch { Write-Warning "Claude: release metadata unavailable or invalid; skipping install: $_"; return }
$needsInstall = $true
if (Get-Item -LiteralPath $nativeExe -Force -ErrorAction SilentlyContinue) {
    $installed = Get-InstalledNativeVersion $nativeExe
    if (-not $installed) { Write-Warning 'Claude: installed version unknown; skipping install'; return }
    $needsInstall = (Compare-NativeVersion $installed $Target) -lt 0
}
try {
    if ($needsInstall) {
        Invoke-WebRequest 'https://claude.ai/install.ps1' -OutFile $installer -UseBasicParsing
        & powershell -NoProfile -ExecutionPolicy Bypass -File $installer -Target $Target
        if ($LASTEXITCODE -ne 0) { throw 'Claude native installer failed' }
    }
    & $nativeExe --version
    if ($LASTEXITCODE -ne 0) { throw 'Claude native executable validation failed' }
    if (Get-Command npm -ErrorAction SilentlyContinue) {
        $npmRoot = (npm root -g | Select-Object -Last 1)
        if ($LASTEXITCODE -ne 0 -or -not $npmRoot -or -not [IO.Path]::IsPathRooted($npmRoot) -or
            -not (Test-Path -LiteralPath $npmRoot -PathType Container)) { Write-Warning 'Cannot resolve global npm root; preserving npm copy' }
        elseif (Test-Path -LiteralPath (Join-Path $npmRoot '@anthropic-ai/claude-code')) {
            try {
                $legacy = Get-Content -Raw -LiteralPath (Join-Path $npmRoot '@anthropic-ai/claude-code/package.json') -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
                if ($legacy.name -cne '@anthropic-ai/claude-code' -or -not (Get-NativeVersion ([string]$legacy.version))) { throw 'Invalid legacy manifest' }
                Copy-Item -LiteralPath $nativeExe -Destination $backup
                npm uninstall -g '@anthropic-ai/claude-code'
                if ($LASTEXITCODE -ne 0) { throw 'Claude npm migration failed' }
            } catch { Write-Warning "Claude: cannot retire legacy package; preserving existing files: $_" }
        }
    }
} finally {
    if ((Test-Path -LiteralPath $backup) -and -not (Test-Path -LiteralPath $nativeExe)) {
        Copy-Item -LiteralPath $backup -Destination $nativeExe
    }
    Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
}
