$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$helper = Join-Path $PSScriptRoot '..\install-grok-native.ps1'
$saved = @{}
foreach ($key in @('USERPROFILE', 'PATH', 'GROK_BIN_DIR', 'GROK_CHANNEL', 'GROK_VERSION')) {
    $saved[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
}
try {
    foreach ($case in @('current', 'newer', 'prerelease', 'outdated', 'missing', 'broken', 'fallback', 'offline', 'invalid', 'pinned', 'custom-bin', 'alpha', 'installer-failed')) {
        & {
            $root = Join-Path $PSScriptRoot "..\..\..\.scratch\grok-test-$case"
            $env:USERPROFILE = $root
            $env:GROK_CHANNEL = if ($case -eq 'alpha') { 'alpha' } else { '' }
            $env:GROK_VERSION = if ($case -eq 'pinned') { '1.0.98' } else { '' }
            $env:GROK_BIN_DIR = if ($case -eq 'custom-bin') { Join-Path $root 'custom bin' } else { '' }
            $bin = if ($env:GROK_BIN_DIR) { $env:GROK_BIN_DIR } else { Join-Path $root '.grok\bin' }
            New-Item -ItemType Directory -Path $bin -Force | Out-Null
            $exe = Join-Path $bin 'grok.exe'
            if ($case -ne 'missing') { Set-Content -LiteralPath $exe -Value 'mock' }
            $global:TestGrokcase = $case
            $global:TestGrokdownloads = 0; $global:TestGrokinstalls = 0; $global:TestGrokmetadata = 0
            $global:LASTEXITCODE = 0
            Set-Item -LiteralPath "Function:$exe" -Value {
                $global:LASTEXITCODE = if ($global:TestGrokcase -eq 'broken') { 1 } else { 0 }
                if ($global:TestGrokcase -in @('outdated', 'installer-failed')) { 'grok 1.0.97 (hash)' }
                elseif ($global:TestGrokcase -eq 'newer') { 'grok 1.0.99 (hash)' }
                elseif ($global:TestGrokcase -eq 'prerelease') { 'grok 1.0.98-rc.1 (hash)' }
                else { 'grok 1.0.98 (hash)' }
            }
            function Invoke-RestMethod {
                param($Uri, $TimeoutSec, $ErrorAction)
                $global:TestGrokmetadata++
                if ($global:TestGrokcase -eq 'alpha' -and $Uri -notlike '*/alpha') { throw 'Wrong channel' }
                if ($global:TestGrokcase -eq 'offline' -or ($global:TestGrokcase -eq 'fallback' -and $Uri -like 'https://x.ai/*')) { throw 'offline' }
                if ($global:TestGrokcase -eq 'invalid') { return '<html>error</html>' }
                "1.0.98`n"
            }
            function Invoke-WebRequest {
                param($Uri, $OutFile, $ErrorAction, [switch]$UseBasicParsing)
                $global:TestGrokdownloads++
                Set-Content -LiteralPath $OutFile -Value '# mock installer'
            }
            function powershell {
                $global:TestGrokinstalls++
                if (($args -join ' ') -notmatch '-Version 1\.0\.98$') { throw 'Version not pinned' }
                $global:LASTEXITCODE = if ($global:TestGrokcase -eq 'installer-failed') { 1 } else { 0 }
            }
            $message = ''
            try { & $helper | Out-Null } catch { $message = $_.Exception.Message }
            $needsInstall = $case -in @('outdated', 'prerelease', 'missing', 'broken', 'installer-failed')
            if ($global:TestGrokinstalls -ne [int]$needsInstall -or $global:TestGrokdownloads -ne [int]$needsInstall) { throw "${case}: unexpected downloads/installs" }
            if ($case -in @('offline', 'invalid', 'installer-failed')) {
                if (-not $message) { throw "${case}: expected failure" }
            } elseif ($message) { throw "${case}: $message" }
            if ($case -eq 'pinned' -and $global:TestGrokmetadata -ne 0) { throw 'Pinned version fetched metadata' }
            if ($case -eq 'fallback' -and $global:TestGrokmetadata -ne 2) { throw 'Fallback not used' }
            "${case}: PASS"
        }
    }
} finally {
    foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key], 'Process') }
}
