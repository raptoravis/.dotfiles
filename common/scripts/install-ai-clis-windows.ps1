# CLI-only entry point for cargo make; desktop apps stay in install-windows.ps1.
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'install-claude-native.ps1')
& (Join-Path $PSScriptRoot 'install-opencode-windows.ps1')

function Invoke-OfficialInstaller($Url, [string[]]$InstallerArgs = @()) {
    $file = Join-Path ([IO.Path]::GetTempPath()) ('agent-install-' + [guid]::NewGuid() + '.ps1')
    try {
        Invoke-WebRequest $Url -OutFile $file -UseBasicParsing
        & powershell -NoProfile -ExecutionPolicy Bypass -File $file @InstallerArgs
        if ($LASTEXITCODE -ne 0) { throw "Installer failed: $Url" }
    } finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
}

if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { throw 'npm is required for Codex, Pi and DeepSeek Harness' }
$npmRoot = (npm root -g | Select-Object -Last 1)
if ($LASTEXITCODE -ne 0 -or -not $npmRoot) { throw 'Cannot resolve global npm root' }
foreach ($pkg in @('@mariozechner/pi-coding-agent', '@xai-official/grok')) {
    if (Test-Path -LiteralPath (Join-Path $npmRoot $pkg)) {
        npm uninstall -g $pkg
        if ($LASTEXITCODE -ne 0) { throw "Package migration failed: $pkg" }
    }
}
foreach ($pkg in @('@openai/codex', '@deepseek-ai/dsh', '@deepseek-harness-tui/dsh-tui', '@earendil-works/pi-coding-agent')) {
    $flags = if ($pkg -eq '@earendil-works/pi-coding-agent') { @('--ignore-scripts') } else { @() }
    npm install -g $pkg @flags
    if ($LASTEXITCODE -ne 0) { throw "npm installation failed: $pkg" }
}
Invoke-OfficialInstaller 'https://x.ai/cli/install.ps1'
Invoke-OfficialInstaller 'https://omp.sh/install.ps1' @('-Binary')
Invoke-OfficialInstaller 'https://antigravity.google/cli/install.ps1'
