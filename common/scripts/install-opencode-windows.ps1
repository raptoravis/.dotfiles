# Official standalone CLI downloads linked from https://opencode.ai/docs/.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'install-native-state.ps1')
$nativeArch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
$arch = switch ($nativeArch) {
    'AMD64' { 'x64' }
    'ARM64' { 'arm64' }
    default { throw "Unsupported OpenCode architecture: $nativeArch" }
}
$binDir = Join-Path $env:USERPROFILE '.local\bin'
$exe = Join-Path $binDir 'opencode.exe'
$url = "https://opencode.ai/update/api/latest/cli/opencode/opencode-windows-$arch.zip"
$head = Invoke-WebRequest $url -Method Head -UseBasicParsing
$resolved = if ($head.BaseResponse.PSObject.Properties['ResponseUri']) {
    $head.BaseResponse.ResponseUri.AbsoluteUri # Windows PowerShell 5.1
} else { $head.BaseResponse.RequestMessage.RequestUri.AbsoluteUri }
if ($resolved -notmatch '^https://opencode\.ai/files/bin/(2\.[0-9]+\.[0-9]+)/opencode-windows-(x64|arm64)\.zip$') {
    throw "Unexpected OpenCode download URL: $resolved"
}
$latest = $Matches[1]
if ($Matches[2] -ne $arch) { throw 'OpenCode download architecture mismatch' }
function ConvertTo-OpenCodeVersion ($Output) {
    # Capture all native output before inspecting it so the process has exited.
    $line = @($Output) | Select-Object -First 1
    ([string]$line).Trim() -replace '^(?:opencode\s+)?v?', ''
}
$ready = $false
if (Test-Path -LiteralPath $exe) {
    try {
        $installed = ConvertTo-OpenCodeVersion @(& $exe --version 2>$null)
        if ($LASTEXITCODE -ne 0 -or -not $installed -or (Get-NativeVersion $installed) -cne $installed) {
            throw 'Invalid installed version'
        }
        $ready = (Compare-NativeVersion $installed $latest) -ge 0
    } catch { throw "Cannot determine installed OpenCode version; preserving executable: $exe ($_)" }
}
$staging = Join-Path ([IO.Path]::GetTempPath()) ('opencode-install-' + [guid]::NewGuid())
try {
    if ($ready) {
        New-Item -ItemType Directory -Path $staging | Out-Null
        $candidate = Join-Path $staging 'opencode.exe'
        Copy-Item -LiteralPath $exe -Destination $candidate
    }
    if (-not $ready) {
        New-Item -ItemType Directory -Path $staging | Out-Null
        $zip = Join-Path $staging 'opencode.zip'
        Invoke-WebRequest $resolved -OutFile $zip -UseBasicParsing
        Expand-Archive -LiteralPath $zip -DestinationPath (Join-Path $staging 'expanded')
        $candidates = @(Get-ChildItem -LiteralPath (Join-Path $staging 'expanded') -Filter opencode.exe -Recurse -File)
        if ($candidates.Count -ne 1) { throw 'Archive must contain exactly one opencode.exe' }
        $candidate = $candidates[0].FullName
        $version = ConvertTo-OpenCodeVersion @(& $candidate --version)
        if ($LASTEXITCODE -ne 0 -or ([string]$version).Trim() -ne $latest) {
            throw 'Downloaded OpenCode executable version validation failed'
        }
    }
    # Publish first: a locked destination must not remove the working npm copy.
    if (-not $ready) {
        New-Item -ItemType Directory -Force -Path $binDir | Out-Null
        Copy-Item -LiteralPath $candidate -Destination $exe -Force
    }
    # Both old npm packages own the opencode command.
    if (Get-Command npm -ErrorAction SilentlyContinue) {
        $npmRoot = (npm root -g | Select-Object -Last 1)
        if ($LASTEXITCODE -ne 0 -or -not $npmRoot) { throw 'Cannot resolve global npm root' }
        foreach ($pkg in @('opencode-ai', '@opencode/cli')) {
            if (Test-Path -LiteralPath (Join-Path $npmRoot $pkg)) {
                npm uninstall -g $pkg
                if ($LASTEXITCODE -ne 0) { throw "OpenCode npm migration failed: $pkg" }
            }
        }
    }
    # A custom npm prefix may share our bin directory and remove the launcher.
    if (-not (Test-Path -LiteralPath $exe)) {
        Copy-Item -LiteralPath $candidate -Destination $exe
    }
    & $exe --version
    if ($LASTEXITCODE -ne 0) { throw 'Installed OpenCode validation failed' }
    $userPath = [Environment]::GetEnvironmentVariable('PATH', 'User')
    $entries = @($userPath -split ';' | Where-Object { $_ -and $_.TrimEnd('\') -ine $binDir.TrimEnd('\') })
    [Environment]::SetEnvironmentVariable('PATH', (@($binDir) + $entries -join ';'), 'User')
} finally {
    # The random staging directory is the only recursive cleanup target.
    if (Test-Path -LiteralPath $staging) {
        $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
        $resolvedStaging = [IO.Path]::GetFullPath($staging)
        if (-not $resolvedStaging.StartsWith($tempRoot, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'OpenCode staging directory escaped the temporary root'
        }
        for ($attempt = 0; $attempt -lt 3; $attempt++) {
            try {
                Remove-Item -LiteralPath $resolvedStaging -Recurse -Force -ErrorAction Stop
                break
            } catch {
                if ($attempt -lt 2) {
                    Start-Sleep -Milliseconds 500
                } else {
                    # Cleanup must not replace an installation failure or turn
                    # an otherwise successful installation into a failure.
                    Write-Warning "OpenCode temporary cleanup failed at ${resolvedStaging}: $_" -WarningAction Continue
                }
            }
        }
    }
}
