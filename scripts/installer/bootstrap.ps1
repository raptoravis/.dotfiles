# Called in a separate Windows PowerShell 5.1 process by bootstrap.cmd.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$installer = Join-Path $root 'install.py'
$localProxies = @('http://127.0.0.1:7890', 'http://127.0.0.1:7897')
$bin = Join-Path $env:USERPROFILE '.local\bin'
$prepare = $false
$clash = $false
$proxy = $null
$installerArgs = @()

for ($i = 0; $i -lt $args.Count; $i++) {
    switch -Regex ($args[$i]) {
        '^--prepare-only$' { $prepare = $true }
        '^--clash$' { $clash = $true }
        '^--proxy-url$' {
            $i++
            if ($i -ge $args.Count -or $args[$i] -like '--*') {
                throw 'Missing --proxy-url value (use --proxy-url= for direct access)'
            }
            $proxy = $args[$i]
        }
        '^--proxy-url=(.*)$' { $proxy = $Matches[1] }
        '^(-h|--help)$' {
            Write-Host 'Usage: bootstrap.cmd [--prepare-only] [--clash | --proxy-url URL] [install.py options]'
            Write-Host 'Default: prepare networking, uv and Python, then run install.py. Use --proxy-url= for direct access.'
            exit 0
        }
        default { $installerArgs += $args[$i] }
    }
}
if ($clash -and $null -ne $proxy) { throw 'Use either --clash or --proxy-url.' }
if (!(Test-Path -LiteralPath $installer)) { throw 'Run from a complete checkout of the dotfiles repository.' }
$offlineMode = $installerArgs -match '^--(dry-run|scan-desktop-apps|uninstall-?agents)$'
$pins = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'bootstrap.sha256')

function Get-ReleasePin([string]$suffix) {
    foreach ($line in $pins) {
        if ($line.EndsWith($suffix)) { return $line -split '\s+' }
    }
    throw "No pinned installer for $suffix"
}

function Assert-Checksum([string]$file, [string]$expected) {
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash -ne $expected) {
        throw "SHA-256 mismatch: $file"
    }
}

$arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
$target = switch ($arch) {
    'AMD64' { 'x86_64' }
    'ARM64' { 'aarch64' }
    default { throw "Unsupported architecture: $arch" }
}
$uvHash, $uvRelease = Get-ReleasePin "/uv-$target-pc-windows-msvc.zip"
$uvUrl = "https://github.com/astral-sh/uv/releases/download/$uvRelease"

function Set-SessionProxy([string]$url) {
    $env:HTTP_PROXY = $env:HTTPS_PROXY = $env:ALL_PROXY = $url
    $env:NO_PROXY = if ($url) { 'localhost,127.0.0.1' } else { '*' }
}

function Test-ReleaseAccess {
    $result = curl.exe -q -fsL --proto '=https' --connect-timeout 3 --max-time 8 "$uvUrl.sha256"
    return $LASTEXITCODE -eq 0 -and $result -like "$uvHash *"
}

function Select-LocalProxy {
    foreach ($url in $localProxies) {
        Set-SessionProxy $url
        if (Test-ReleaseAccess) { return $true }
    }
    Set-SessionProxy ''
    return $false
}

function Find-ClashVerge {
    $command = Get-Command clash-verge.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    foreach ($dir in @($env:ProgramW6432, $env:ProgramFiles, $env:LOCALAPPDATA, "$env:LOCALAPPDATA\Programs")) {
        $path = "$dir\Clash Verge\clash-verge.exe"
        if (Test-Path -LiteralPath $path -PathType Leaf) { return $path }
    }
}

function Start-ClashVerge {
    $exe = Find-ClashVerge
    if (!$exe) {
        if ($arch -ne 'AMD64') { throw 'No bundled ARM64 installer. Start a proxy or pass --proxy-url URL.' }
        $hash, $asset = Get-ReleasePin '_x64-setup.exe'
        $file = Join-Path $root "common\vendor\$asset"
        Assert-Checksum $file $hash
        Write-Host '[bootstrap] Installing bundled Clash Verge...'
        $setup = Start-Process -FilePath $file -ArgumentList '/S' -PassThru -Wait -WindowStyle Hidden
        if ($setup.ExitCode -ne 0) { throw "Clash Verge setup failed (exit $($setup.ExitCode))." }
        $exe = Find-ClashVerge
    }
    if ($exe) { Start-Process -FilePath $exe }
    Write-Host '[bootstrap] Open Clash Verge, import your subscription and select a working node (port 7890 or 7897).'
    $deadline = [DateTime]::UtcNow.AddMinutes(5)
    while (!(Select-LocalProxy)) {
        if ([DateTime]::UtcNow -ge $deadline) { throw 'Proxy not ready after 5 minutes. Check Clash and rerun.' }
        Start-Sleep -Seconds 3
    }
}

$inherited = @($env:HTTPS_PROXY, $env:HTTP_PROXY, $env:ALL_PROXY) | Where-Object { $_ } | Select-Object -First 1
$autoProxy = $true
if ($null -ne $proxy) {
    $autoProxy = $false
    Set-SessionProxy $proxy
    $installerArgs += "--proxy-url=$proxy"
} elseif (!$clash -and $inherited -and $inherited -notin $localProxies) {
    $autoProxy = $false
    $env:HTTPS_PROXY = $inherited
}
if (!$autoProxy) {
    if (!$offlineMode -and $env:HTTPS_PROXY -and !(Test-ReleaseAccess)) {
        throw 'Cannot reach GitHub Releases with the configured proxy. Check it or use --proxy-url= for direct access.'
    }
} elseif (!$offlineMode) {
    if (!(Select-LocalProxy)) {
        if (!$clash -and (Test-ReleaseAccess)) {
            Write-Host '[bootstrap] GitHub Releases reachable directly.'
        } else {
            Start-ClashVerge
        }
    }
    if ($env:HTTPS_PROXY) { Write-Host "[bootstrap] Using local proxy $env:HTTPS_PROXY." }
    $installerArgs += "--proxy-url=$env:HTTPS_PROXY"
}

function Install-Uv {
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
    $zip = Join-Path $tmp 'uv.zip'
    New-Item -ItemType Directory -Path $tmp | Out-Null
    try {
        Write-Host "[bootstrap] Downloading $uvRelease"
        curl.exe -q -fsSL --proto '=https' --retry 2 --connect-timeout 15 --max-time 300 -o $zip $uvUrl
        if ($LASTEXITCODE) { throw 'uv download failed. Check your proxy or retry with --clash.' }
        Assert-Checksum $zip $uvHash
        Expand-Archive -LiteralPath $zip -DestinationPath $tmp
        New-Item -ItemType Directory -Force -Path $bin | Out-Null
        Copy-Item -LiteralPath "$tmp\uv.exe", "$tmp\uvx.exe", "$tmp\uvw.exe" -Destination $bin
        if (($env:PATH -split ';') -notcontains $bin) {
            & "$bin\uv.exe" python update-shell
            if ($LASTEXITCODE) { Write-Warning "Add $bin to PATH in new shells." }
        }
    } finally {
        Remove-Item -LiteralPath $tmp -Force -Recurse
    }
}

function Find-Python {
    # Windows PowerShell treats redirected stderr as an error even for a normal lookup miss.
    $ErrorActionPreference = 'Continue'
    if ($offlineMode) {
        $candidates = Get-Command python.exe, python3.exe -CommandType Application -ErrorAction SilentlyContinue
        foreach ($cmd in $candidates) {
            & $cmd.Source -I -S -c 'import sys; sys.exit(sys.version_info < (3, 10))' *> $null
            if ($? -and $LASTEXITCODE -eq 0) { return $cmd.Source }
        }
        if (!(Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue)) { return }
    }
    uv.exe python find --offline --system --no-python-downloads '>=3.10' 2>$null
}

if (!(Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue) -and
    (Test-Path -LiteralPath "$bin\uv.exe" -PathType Leaf)) {
    $env:PATH = "$bin;$env:PATH"
}
if (!$offlineMode) {
    if (!(Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue)) {
        Install-Uv
        $env:PATH = "$bin;$env:PATH"
    }
    uv.exe --version
    if ($LASTEXITCODE) { throw 'Cannot run uv.' }
}
$python = Find-Python
if (!$python) {
    if ($offlineMode) { throw 'This mode requires an existing Python 3.10+. Run bootstrap.cmd --prepare-only first.' }
    uv.exe python install --default --no-registry 3.13
    if ($LASTEXITCODE) { throw 'Python installation failed. Check your proxy or retry with --clash.' }
    $python = Find-Python
}
if (!$python) { throw 'uv could not locate Python >=3.10.' }
$env:PATH = "$(Split-Path -Parent $python);$env:PATH"
& $python --version
if ($LASTEXITCODE) { throw 'Cannot run Python.' }
if ($prepare) {
    Write-Host "[bootstrap] Ready ($python). Rerun without --prepare-only to start install.py."
    exit 0
}
& $python $installer @installerArgs
exit $LASTEXITCODE
