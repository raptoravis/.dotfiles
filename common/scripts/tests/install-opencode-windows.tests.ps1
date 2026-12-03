$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$helper = Join-Path $PSScriptRoot '..\install-opencode-windows.ps1'
# Replace only the persistent PATH write in the isolated test copy.
. (Join-Path $PSScriptRoot '../install-native-state.ps1')
$helperSource = (Get-Content -LiteralPath $helper -Raw).Replace(". (Join-Path `$PSScriptRoot 'install-native-state.ps1')", '')
$tokens = $null; $parseErrors = $null
$ast = [Management.Automation.Language.Parser]::ParseInput($helperSource, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }
$pathWrites = @($ast.FindAll({ param($node)
    $node -is [Management.Automation.Language.InvokeMemberExpressionAst] -and
    $node.Member.Value -eq 'SetEnvironmentVariable'
}, $true))
if ($pathWrites.Count -ne 1) { throw 'Expected one persistent PATH write' }
$extent = $pathWrites[0].Extent
$helperBlock = [scriptblock]::Create($helperSource.Remove($extent.StartOffset, $extent.EndOffset - $extent.StartOffset).Insert($extent.StartOffset, '$null = $entries'))
$savedProfile = $env:USERPROFILE
$savedArch = $env:PROCESSOR_ARCHITECTURE
$savedWowArch = $env:PROCESSOR_ARCHITEW6432
try {
    foreach ($case in @('ready', 'ready-prefixed', 'installed-newer', 'installed-version-failed', 'install', 'install-prefixed', 'wrong-version', 'migration-failed', 'bad-url', 'locked-destination', 'cleanup-retry', 'cleanup-failed', 'wrong-version-cleanup-failed', 'success-cleanup-failed')) {
        & {
            $global:TestOpenCodecase = $case
            $global:TestOpenCodedownloads = 0
            $global:TestOpenCodeuninstalls = 0
            $global:LASTEXITCODE = 0
            $global:TestOpenCodecleanupCalls = 0
            $global:TestOpenCodewarnings = 0
            $root = Join-Path (Join-Path $PSScriptRoot '..\..\..\.scratch') ('opencode-test-' + $case)
            $env:USERPROFILE = $root
            $env:PROCESSOR_ARCHITECTURE = 'AMD64'
            $env:PROCESSOR_ARCHITEW6432 = ''
            New-Item -ItemType Directory -Force -Path (Join-Path $root '.local\bin'), (Join-Path $root 'npm\@opencode\cli') | Out-Null
            $native = Join-Path $root '.local\bin\opencode.exe'
            if ($case -like 'ready*' -or $case -like 'installed-*') { Set-Content -LiteralPath $native -Value 'mock' }
            elseif (Test-Path -LiteralPath $native) { Remove-Item -LiteralPath $native }
            $global:TestOpenCodenativeCalls = 0
            Set-Item -LiteralPath "Function:$native" -Value {
                $global:TestOpenCodenativeCalls++
                if ($global:TestOpenCodecase -ne 'success-cleanup-failed' -and
                    (($global:TestOpenCodecase -notlike 'ready*' -and $global:TestOpenCodecase -notlike 'installed-*') -or $global:TestOpenCodenativeCalls -gt 1)) { throw 'VALIDATED_BEFORE_PATH_WRITE' }
                $global:LASTEXITCODE = 0
                if ($global:TestOpenCodecase -eq 'installed-version-failed') { $global:LASTEXITCODE = 1; return 'unreadable' }
                if ($global:TestOpenCodecase -eq 'installed-newer') { return '2.5.0' }
                if ($global:TestOpenCodecase -eq 'ready-prefixed') { 'opencode v2.4.3' } else { '2.4.3' }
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
            function Remove-Item {
                param($LiteralPath, [switch]$Recurse, [switch]$Force, $ErrorAction)
                if ($LiteralPath -like '*opencode-install-*') {
                    $global:TestOpenCodecleanupCalls++
                    if ($global:TestOpenCodecase -like '*cleanup-failed' -or
                        ($global:TestOpenCodecase -eq 'cleanup-retry' -and $global:TestOpenCodecleanupCalls -eq 1)) {
                        throw 'temporary executable access denied'
                    }
                }
                Microsoft.PowerShell.Management\Remove-Item -LiteralPath $LiteralPath -Recurse:$Recurse -Force:$Force
            }
            function Start-Sleep { param($Milliseconds) }
            $WarningPreference = 'Stop'
            function Write-Warning {
                param($Message, $WarningAction)
                $global:TestOpenCodewarnings++
                Microsoft.PowerShell.Utility\Write-Warning -Message $Message -WarningAction $WarningAction
            }
            function Expand-Archive {
                param($LiteralPath, $DestinationPath)
                New-Item -ItemType Directory -Force -Path $DestinationPath | Out-Null
                $binary = Join-Path $DestinationPath 'opencode.exe'
                Set-Content -LiteralPath $binary -Value 'mock executable'
                Set-Item -LiteralPath "Function:script:$binary" -Value {
                    $global:LASTEXITCODE = 0
                    if ($global:TestOpenCodecase -like 'wrong-version*') { '1.0.0' }
                    elseif ($global:TestOpenCodecase -eq 'install-prefixed') { 'opencode v2.4.3' }
                    else { '2.4.3' }
                }
            }
            $message = ''
            try { & $helperBlock | Out-Null } catch { $message = $_.Exception.Message }
            switch ($case) {
                'installed-newer' { if ($global:TestOpenCodedownloads -ne 0 -or $message -ne 'VALIDATED_BEFORE_PATH_WRITE' -or (Get-Content -LiteralPath $native) -ne 'mock') { throw "installed-newer failed: $message" } }
                'installed-version-failed' { if ($global:TestOpenCodedownloads -ne 0 -or $global:TestOpenCodeuninstalls -ne 0 -or $message -notlike '*Cannot determine installed OpenCode version*' -or (Get-Content -LiteralPath $native) -ne 'mock') { throw "installed-version-failed failed: $message" } }
                'ready' { if ($global:TestOpenCodedownloads -ne 0 -or $message -ne 'VALIDATED_BEFORE_PATH_WRITE') { throw "ready failed: $message" } }
                'install' { if ($global:TestOpenCodedownloads -ne 1 -or $global:TestOpenCodeuninstalls -ne 1 -or $message -ne 'VALIDATED_BEFORE_PATH_WRITE') { throw "install failed: $message" } }
                'wrong-version' { if ($global:TestOpenCodeuninstalls -ne 0 -or $message -notlike '*version validation failed*') { throw "version check failed: $message" } }
                'migration-failed' { if ($message -notlike '*npm migration failed*') { throw "migration check failed: $message" } }
                'locked-destination' { if ($global:TestOpenCodeuninstalls -ne 0 -or $message -ne 'destination locked') { throw "locked destination failed: $message" } }
                'bad-url' { if ($global:TestOpenCodedownloads -ne 0 -or $message -notlike '*Unexpected OpenCode*') { throw "URL check failed: $message" } }
                'ready-prefixed' { if ($global:TestOpenCodedownloads -ne 0 -or $message -ne 'VALIDATED_BEFORE_PATH_WRITE') { throw "prefixed ready failed: $message" } }
                'install-prefixed' { if ($global:TestOpenCodeuninstalls -ne 1 -or $message -ne 'VALIDATED_BEFORE_PATH_WRITE') { throw "prefixed install failed: $message" } }
                'cleanup-retry' { if ($global:TestOpenCodecleanupCalls -ne 2 -or $global:TestOpenCodewarnings -ne 0 -or $message -ne 'VALIDATED_BEFORE_PATH_WRITE') { throw "cleanup retry failed: $message" } }
                'cleanup-failed' { if ($global:TestOpenCodecleanupCalls -ne 3 -or $global:TestOpenCodewarnings -ne 1 -or $message -ne 'VALIDATED_BEFORE_PATH_WRITE') { throw "cleanup masked original error: $message" } }
                'wrong-version-cleanup-failed' { if ($global:TestOpenCodewarnings -ne 1 -or $global:TestOpenCodeuninstalls -ne 0 -or $message -notlike '*version validation failed*') { throw "cleanup masked validation: $message" } }
                'success-cleanup-failed' { if ($global:TestOpenCodewarnings -ne 1 -or $global:TestOpenCodecleanupCalls -ne 3 -or $message) { throw "cleanup broke successful install: $message" } }
            }
            "${case}: PASS"
        }
    }
} finally {
    $env:USERPROFILE = $savedProfile
    $env:PROCESSOR_ARCHITECTURE = $savedArch
    $env:PROCESSOR_ARCHITEW6432 = $savedWowArch
}
