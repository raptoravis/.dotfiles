$ErrorActionPreference = 'Stop'
$installer = Join-Path ([IO.Path]::GetTempPath()) ('claude-install-' + [guid]::NewGuid() + '.ps1')
$nativeExe = Join-Path $env:USERPROFILE '.local\bin\claude.exe'
$backup = $installer + '.exe'
try {
    Invoke-WebRequest 'https://claude.ai/install.ps1' -OutFile $installer -UseBasicParsing
    & powershell -NoProfile -ExecutionPolicy Bypass -File $installer
    if ($LASTEXITCODE -ne 0) { throw 'Claude native installer failed' }
    & $nativeExe --version
    if ($LASTEXITCODE -ne 0) { throw 'Claude native executable validation failed' }
    Copy-Item -LiteralPath $nativeExe -Destination $backup
    if (Get-Command npm -ErrorAction SilentlyContinue) {
        $npmRoot = (npm root -g | Select-Object -Last 1)
        if ($LASTEXITCODE -ne 0 -or -not $npmRoot) { throw 'Cannot resolve global npm root' }
        if (Test-Path -LiteralPath (Join-Path $npmRoot '@anthropic-ai/claude-code')) {
            npm uninstall -g '@anthropic-ai/claude-code'
            if ($LASTEXITCODE -ne 0) { throw 'Claude npm migration failed' }
        }
    }
} finally {
    if ((Test-Path -LiteralPath $backup) -and -not (Test-Path -LiteralPath $nativeExe)) {
        Copy-Item -LiteralPath $backup -Destination $nativeExe
    }
    Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
}
