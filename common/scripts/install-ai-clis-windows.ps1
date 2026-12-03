# CLI-only entry point for cargo make; desktop apps stay in install-windows.ps1.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'install-npm-cli.ps1')
& (Join-Path $PSScriptRoot 'install-claude-native.ps1')
& (Join-Path $PSScriptRoot 'install-opencode-windows.ps1')
foreach ($pkg in @('@openai/codex', '@deepseek-ai/dsh', '@deepseek-harness-tui/dsh-tui')) {
    Install-NpmCliIfStale $pkg $pkg
}
if (Move-LegacyNpmPackage '@mariozechner/pi-coding-agent') {
    Install-NpmCliIfStale '@earendil-works/pi-coding-agent' Pi @('--ignore-scripts')
}
if (Move-LegacyNpmPackage '@xai-official/grok') {
    & (Join-Path $PSScriptRoot 'install-grok-native.ps1')
}
& (Join-Path $PSScriptRoot 'install-omp-native.ps1')
if (-not (Get-Command agy -ErrorAction SilentlyContinue)) {
    $file = Join-Path ([IO.Path]::GetTempPath()) ('agy-install-' + [guid]::NewGuid() + '.ps1')
    try {
        Invoke-WebRequest 'https://antigravity.google/cli/install.ps1' -OutFile $file -UseBasicParsing
        & powershell -NoProfile -ExecutionPolicy Bypass -File $file
        if ($LASTEXITCODE -ne 0) { throw 'Antigravity installer failed' }
    } finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
}
