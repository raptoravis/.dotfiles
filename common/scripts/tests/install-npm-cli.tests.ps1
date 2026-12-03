$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../install-npm-cli.ps1')
foreach ($exitCode in @(0, 1)) {
    $script:MockNpmExitCode = $exitCode
    function node {
        'npm uninstall emitted progress'
        $global:LASTEXITCODE = $script:MockNpmExitCode
    }
    $result = Move-LegacyNpmPackage '@mariozechner/pi-coding-agent'
    if ($result -isnot [bool] -or $result -ne ($exitCode -eq 0)) { throw "Expected scalar Boolean for exit $exitCode" }
    $continued = $false
    if (Move-LegacyNpmPackage '@xai-official/grok') { $continued = $true }
    if ($continued -ne ($exitCode -eq 0)) { throw 'Failed migration continued into native install' }
}
'npm migration stdout fixtures passed'
