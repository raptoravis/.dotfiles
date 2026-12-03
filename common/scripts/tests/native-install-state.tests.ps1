$ErrorActionPreference = 'Stop'
$saved = @{}
foreach ($key in @('USERPROFILE', 'LOCALAPPDATA', 'PI_INSTALL_DIR', 'PI_BUILD_URL', 'PROCESSOR_ARCHITECTURE', 'PROCESSOR_ARCHITEW6432', 'CLAUDE_TARGET')) {
    $saved[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
}
$root = Join-Path ([IO.Path]::GetTempPath()) ('native-state-' + [guid]::NewGuid())
try {
    foreach ($tool in @('omp', 'claude')) {
        foreach ($case in @('current', 'newer', 'prerelease', 'older', 'missing', 'unknown', 'offline', 'invalid', 'migration', 'npm-failed')) {
            & {
                $homeDir = Join-Path $root "$tool-$case"
                $env:USERPROFILE = $homeDir; $env:LOCALAPPDATA = $homeDir
                $env:PI_INSTALL_DIR = Join-Path $homeDir 'custom omp'; $env:PI_BUILD_URL = 'https://fixture.invalid'
                $env:PROCESSOR_ARCHITEW6432 = 'ARM64'; $env:PROCESSOR_ARCHITECTURE = 'AMD64'
                $env:CLAUDE_TARGET = 'stable'
                $exe = if ($tool -eq 'omp') { Join-Path $env:PI_INSTALL_DIR 'omp.exe' } else { Join-Path $homeDir '.local/bin/claude.exe' }
                New-Item -ItemType Directory -Path (Split-Path $exe) -Force | Out-Null
                $npmDir = Join-Path $homeDir 'npm'
                New-Item -ItemType Directory -Path $npmDir -Force | Out-Null
                if ($case -ne 'missing') { Set-Content -LiteralPath $exe 'marker' }
                if ($case -eq 'migration') {
                    New-Item -ItemType Directory -Path (Join-Path $npmDir '@anthropic-ai/claude-code') -Force | Out-Null
                    Set-Content -LiteralPath (Join-Path $npmDir '@anthropic-ai/claude-code/package.json') '{"name":"@anthropic-ai/claude-code","version":"1.0.0"}'
                }
                $global:NativeTest = @{ Tool=$tool; Case=$case; Exe=$exe; Npm=$npmDir; Downloads=0; Installs=0; Uninstalls=0; Urls=@() }
                Set-Item -LiteralPath "Function:$exe" -Value {
                    $global:LASTEXITCODE = 0
                    $version = switch ($global:NativeTest.Case) {
                        unknown { 'unknown' }; older { '1.0.0' }; newer { '3.0.0' }; prerelease { '2.0.0-rc.1' }; default { '2.0.0' }
                    }
                    if ($global:NativeTest.Tool -eq 'omp' -and $version -ne 'unknown') { "omp/$version" } else { $version }
                }
                function Invoke-RestMethod {
                    param($Uri, $TimeoutSec, $ErrorAction)
                    $global:NativeTest.Urls += $Uri
                    if ($global:NativeTest.Case -eq 'offline') { throw 'offline' }
                    if ($global:NativeTest.Case -eq 'invalid') { return @{} }
                    if ($Uri -like '*/manifest.json') { return @{ platforms=@{ 'win32-arm64'=@{ checksum=('a'*64);binary='claude.exe';size=100 } } } }
                    if ($Uri -like '*/stable') { return '2.0.0' }
                    if ($Uri -notlike 'https://fixture.invalid/*windows-arm64?channel=stable') { throw "Wrong metadata URL: $Uri" }
                    return @{ build=@{version='2.0.0'};file=@{name='omp.exe';sha256=('a'*64)};download='https://fixture.invalid/omp.exe' }
                }
                function Invoke-WebRequest {
                    param($Uri, $OutFile, [switch]$UseBasicParsing)
                    $global:NativeTest.Downloads++
                    Set-Content -LiteralPath $OutFile '# mock'
                }
                function powershell {
                    $global:NativeTest.Installs++
                    if ($global:NativeTest.Tool -eq 'omp' -and ($args -join ' ') -notlike '*-Binary -Ref v2.0.0') { throw 'OMP pin missing' }
                    if ($global:NativeTest.Tool -eq 'claude' -and ($args -join ' ') -notlike '*-Target 2.0.0') { throw 'Claude pin missing' }
                    Set-Content -LiteralPath $global:NativeTest.Exe 'marker'
                    $global:LASTEXITCODE = 0
                }
                function npm {
                    if ($args[0] -eq 'root') {
                        $global:LASTEXITCODE = if ($global:NativeTest.Case -eq 'npm-failed') { 1 } else { 0 }
                        return $global:NativeTest.Npm
                    }
                    if ($args[0] -ne 'uninstall') { throw 'Unexpected npm command' }
                    $global:NativeTest.Uninstalls++
                    Remove-Item -LiteralPath (Join-Path $global:NativeTest.Npm '@anthropic-ai/claude-code/package.json')
                    Remove-Item -LiteralPath (Join-Path $global:NativeTest.Npm '@anthropic-ai/claude-code')
                    Remove-Item -LiteralPath $global:NativeTest.Exe
                    $global:LASTEXITCODE = 0
                }
                $helper = Join-Path $PSScriptRoot "../install-$tool-native.ps1"
                & $helper | Out-Null
                $expected = [int]($case -in @('older', 'missing', 'prerelease'))
                if ($global:NativeTest.Installs -ne $expected -or $global:NativeTest.Downloads -ne $expected) { throw "$tool/$case unexpected installation" }
                if ($case -notin @('older', 'missing', 'prerelease')) {
                    & $helper | Out-Null
                    if ($global:NativeTest.Installs -ne 0 -or $global:NativeTest.Downloads -ne 0) { throw "$tool/$case second run mutated install" }
                }
                $migration = [int]($tool -eq 'claude' -and $case -eq 'migration')
                if ($global:NativeTest.Uninstalls -ne $migration) { throw "$tool/$case migration count" }
                if ((Get-Content -Raw $exe).Trim() -ne 'marker') { throw 'Executable changed' }
                "$tool/$case PASS"
            }
        }
    }
    . (Join-Path $PSScriptRoot '../install-native-state.ps1')
    foreach ($pair in @(@('1.0.0-beta.9', '1.0.0-beta.10', -1), @('1.0.0', '1.0.0-rc.1', 1), @('1.0.0-beta', '1.0.0-alpha', 1))) {
        if ([Math]::Sign((Compare-NativeVersion $pair[0] $pair[1])) -ne $pair[2]) { throw 'Prerelease order' }
    }
} finally {
    foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key], 'Process') }
    if ([IO.Path]::GetFullPath($root).StartsWith([IO.Path]::GetFullPath([IO.Path]::GetTempPath()))) { Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue }
}
