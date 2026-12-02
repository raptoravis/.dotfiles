$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$helper = Join-Path $PSScriptRoot '..\install-opencode-windows.ps1'
$savedProfile = $env:USERPROFILE
$savedArch = $env:PROCESSOR_ARCHITECTURE
$savedWowArch = $env:PROCESSOR_ARCHITEW6432
try {
    foreach ($case in @('ready', 'install', 'wrong-version', 'migration-failed', 'bad-url', 'locked-destination')) {
        & {
            $global:TestOpenCodecase = $case
            $global:TestOpenCodedownloads = 0
            $global:TestOpenCodeuninstalls = 0
            $global:LASTEXITCODE = 0
            $root = Join-Path (Join-Path $PSScriptRoot '..\..\..\.scratch') ('opencode-test-' + $case)
            $env:USERPROFILE = $root
            $env:PROCESSOR_ARCHITECTURE = 'AMD64'
            $env:PROCESSOR_ARCHITEW6432 = ''
            New-Item -ItemType Directory -Force -Path (Join-Path $root '.local\bin'), (Join-Path $root 'npm\@opencode\cli') | Out-Null
            $native = Join-Path $root '.local\bin\opencode.exe'
            if ($case -eq 'ready') { Set-Content -LiteralPath $native -Value 'mock' }
            elseif (Test-Path -LiteralPath $native) { Remove-Item -LiteralPath $native }
            $global:TestOpenCodenativeCalls = 0
            Set-Item -LiteralPath "Function:$native" -Value {
                $global:TestOpenCodenativeCalls++
                if ($global:TestOpenCodecase -ne 'ready' -or $global:TestOpenCodenativeCalls -gt 1) { throw 'VALIDATED_BEFORE_PATH_WRITE' }
                $global:LASTEXITCODE = 0
                '2.4.3'
            }
            function npm {
                if ($args[0] -eq 'root') { $global:LASTEXITCODE = 0; Join-Path $env:USERPROFILE 'npm' }
                else { $global:TestOpenCodeuninstalls++; $global:LASTEXITCODE = if ($global:TestOpenCodecase -eq 'migration-failed') { 1 } else { 0 } }
            }
            function Invoke-WebRequest {
                param($Uri, $Method, $OutFile, [switch]$UseBasicParsing)
                if ($Method -eq 'Head') {
                    $url = if ($global:TestOpenCodecase -eq 'bad-url') { 'https://example.com/bad.zip' } else { 'https://opencode.ai/files/bin/2.4.3/opencode-windows-x64.zip' }
                    return [pscustomobject]@{ BaseResponse = [pscustomobject]@{ RequestMessage = [pscustomobject]@{ RequestUri = [uri]$url } } }
                }
                $global:TestOpenCodedownloads++
                Set-Content -LiteralPath $OutFile -Value 'mock archive'
            }
            function Copy-Item {
                param($LiteralPath, $Destination, [switch]$Force)
                if ($global:TestOpenCodecase -eq 'locked-destination' -and $Destination -like '*\.local\bin\opencode.exe') { throw 'destination locked' }
                Microsoft.PowerShell.Management\Copy-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force
            }
            function Expand-Archive {
                param($LiteralPath, $DestinationPath)
                New-Item -ItemType Directory -Force -Path $DestinationPath | Out-Null
                $binary = Join-Path $DestinationPath 'opencode.exe'
                Set-Content -LiteralPath $binary -Value 'mock executable'
                Set-Item -LiteralPath "Function:script:$binary" -Value {
                    $global:LASTEXITCODE = 0
                    if ($global:TestOpenCodecase -eq 'wrong-version') { '1.0.0' } else { '2.4.3' }
                }
            }
            $message = ''
            try { & $helper } catch { $message = $_.Exception.Message }
            switch ($case) {
                'ready' { if ($global:TestOpenCodedownloads -ne 0 -or $message -ne 'VALIDATED_BEFORE_PATH_WRITE') { throw "ready failed: $message" } }
                'install' { if ($global:TestOpenCodedownloads -ne 1 -or $global:TestOpenCodeuninstalls -ne 1 -or $message -ne 'VALIDATED_BEFORE_PATH_WRITE') { throw "install failed: $message" } }
                'wrong-version' { if ($global:TestOpenCodeuninstalls -ne 0 -or $message -notlike '*version validation failed*') { throw "version check failed: $message" } }
                'migration-failed' { if ($message -notlike '*npm migration failed*') { throw "migration check failed: $message" } }
                'locked-destination' { if ($global:TestOpenCodeuninstalls -ne 0 -or $message -ne 'destination locked') { throw "locked destination failed: $message" } }
                'bad-url' { if ($global:TestOpenCodedownloads -ne 0 -or $message -notlike '*Unexpected OpenCode*') { throw "URL check failed: $message" } }
            }
            "${case}: PASS"
        }
    }
} finally {
    $env:USERPROFILE = $savedProfile
    $env:PROCESSOR_ARCHITECTURE = $savedArch
    $env:PROCESSOR_ARCHITEW6432 = $savedWowArch
}
