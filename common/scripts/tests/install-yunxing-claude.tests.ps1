$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
$PluginStateHelper = Join-Path $repoRoot 'common\scripts\plugin-install-state.mjs'
$tokens = $null; $errors = $null
$source = Get-Content (Join-Path $repoRoot 'install-windows.ps1') -Raw -Encoding UTF8
$ast = [Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($name in @('Get-PluginInstallState', 'Install-YunxingClaudePlugin', 'Get-DshPluginName', 'Install-OrUpdate-DshPlugins')) {
    $definition = $ast.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name }, $true)
    Invoke-Expression $definition.Extent.Text
}
$fixture = Join-Path ([IO.Path]::GetTempPath()) ('plugin-tests-' + [guid]::NewGuid())
New-Item -ItemType Directory $fixture | Out-Null
function Write-Warn2 ($text) { Write-Host $text }
function Write-Step ($text) { Write-Host $text }
function Show-DshPluginFailure ($text) { Write-Host $text }
function Test-Cmd { return $true }
try {
    foreach ($plugin in @('yunxing', 'claude-hud')) {
        $catalog = Join-Path $fixture "$plugin\.claude-plugin"
        New-Item -ItemType Directory $catalog -Force | Out-Null
        @{ plugins = @(@{ name = $plugin; source = './' }) } | ConvertTo-Json -Depth 4 | Set-Content (Join-Path $catalog 'marketplace.json')
        @{ name = $plugin; version = '2' } | ConvertTo-Json | Set-Content (Join-Path $catalog 'plugin.json')
        foreach ($case in @('current', 'disabled', 'stale', 'missing', 'project-only', 'local-only', 'bad-list', 'list-failed', 'catalog-failed', 'refresh-failed', 'invalid-manifest', 'update-failed')) {
            $calls = [Collections.Generic.List[string]]::new()
            function claude {
                $command = $args -join ' '; $calls.Add($command); $global:LASTEXITCODE = 0
                if (($case -eq 'list-failed' -and $command -eq 'plugin list --json') -or
                    ($case -eq 'catalog-failed' -and $command -eq 'plugin marketplace list --json') -or
                    ($case -eq 'refresh-failed' -and $command -eq "plugin marketplace update $plugin") -or
                    ($case -eq 'update-failed' -and $command -eq "plugin update $plugin@$plugin --scope user")) { $global:LASTEXITCODE = 1; return }
                if ($command -eq 'plugin marketplace list --json') {
                    ConvertTo-Json -InputObject @(@{ name = $plugin; installLocation = (Join-Path $fixture $plugin) }) -Compress
                } elseif ($command -eq 'plugin list --json') {
                    if ($case -eq 'missing') { return '[]' }
                    if ($case -eq 'bad-list') { return '{}' }
                    $version = if ($case -in @('stale', 'update-failed')) { '1' } else { '2' }
                    $scope = if ($case -eq 'project-only') { 'project' } elseif ($case -eq 'local-only') { 'local' } else { 'user' }
                    ConvertTo-Json -InputObject @(@{ id = "$plugin@$plugin"; scope = $scope; version = $version; enabled = ($case -ne 'disabled') }) -Compress
                }
            }
            if ($case -eq 'invalid-manifest') { '{}' | Set-Content (Join-Path $catalog 'plugin.json') }
            $failure = ''
            try { 1..2 | ForEach-Object { Install-YunxingClaudePlugin $plugin "owner/$plugin" } } catch { $failure = $_.Exception.Message }
            if ($case -in @('project-only', 'local-only') -and $failure -notmatch 'state unknown') { throw 'Scope refusal missing' }
            $mutations = @($calls | Where-Object { $_ -match '^plugin (install|update) ' })
            $expected = switch ($case) { stale { 2 } missing { 2 } update-failed { 1 } default { 0 } }
            if ($mutations.Count -ne $expected) { throw "${plugin}/${case}: unexpected mutations: $mutations ($failure)" }
            if ($case -in @('stale', 'update-failed') -and $mutations[0] -ne "plugin update $plugin@$plugin --scope user") { throw 'Scope/update changed' }
            if (@($calls | Where-Object { $_ -match 'enable|disable' }).Count) { throw 'Enabled state changed' }
            if ($case -eq 'invalid-manifest') { @{ name = $plugin; version = '2' } | ConvertTo-Json | Set-Content (Join-Path $catalog 'plugin.json') }
            "Claude ${plugin}/${case}: PASS"
        }
    }
    $DshHome = $fixture
    foreach ($case in @('current', 'stale', 'missing', 'list-failed', 'invalid-list', 'null-dependencies', 'bad-outdated', 'outdated-failed')) {
        $calls = [Collections.Generic.List[string]]::new()
        function dsh {
            $command = $args -join ' '; $calls.Add($command); $global:LASTEXITCODE = 0
            if ($command -match ' list --json$') {
                if ($case -eq 'list-failed') { $global:LASTEXITCODE = 1; return }
                if ($case -eq 'invalid-list') { return 'unexpected output' }
                if ($case -eq 'null-dependencies') { return '[{"name":"profile","path":"/profile","dependencies":null}]' }
                if ($case -eq 'missing') { return '[{"name":"dsh-profile-dsh-tui","path":"/profile"}]' }
                return '[{"name":"dsh-profile-dsh-tui","path":"/profile","dependencies":{"yunxing":{"version":"2"}}}]'
            }
        }
        function pnpm {
            $calls.Add('pnpm ' + ($args -join ' ')); $global:LASTEXITCODE = 0
            switch ($case) {
                stale { $global:LASTEXITCODE = 1; '{"yunxing":{"current":"1","latest":"2"}}' }
                bad-outdated { '[]' }
                outdated-failed { $global:LASTEXITCODE = 2; '{}' }
                default { '{}' }
            }
        }
        1..2 | ForEach-Object { Install-OrUpdate-DshPlugins 'dsh-tui' @('github:raptoravis/yunxing') }
        $mutations = @($calls | Where-Object { $_ -match ' (add|update) ' })
        $expected = if ($case -in @('stale', 'missing')) { 2 } else { 0 }
        if ($mutations.Count -ne $expected) { throw "DSH ${case}: unexpected mutations: $mutations" }
        "DSH ${case}: PASS"
    }
    $YunxingSrc = Join-Path $fixture 'yunxing'
    $CodexHome = Join-Path $fixture 'codex'
    New-Item -ItemType Directory (Join-Path $YunxingSrc '.codex-plugin') -Force | Out-Null
    New-Item -ItemType Directory (Join-Path $CodexHome '.tmp\marketplaces\yunxing\.git') -Force | Out-Null
    '{"name":"yunxing","version":"2"}' | Set-Content (Join-Path $YunxingSrc '.codex-plugin\plugin.json')
    $start = $source.IndexOf('if (Test-Cmd codex)', $source.IndexOf('$YunxingFresh = $false'))
    $codexBlock = $source.Substring($start, $source.IndexOf('# OpenCode ', $start) - $start)
    foreach ($case in @('current', 'stale', 'missing', 'inventory-failed', 'invalid', 'refresh-failed', 'prerequisite-failed', 'checkout-failed')) {
        $calls = [Collections.Generic.List[string]]::new()
        $cache = Join-Path $CodexHome 'plugins\cache\yunxing'
        New-Item -ItemType Directory $cache -Force | Out-Null
        $YunxingFresh = $case -ne 'checkout-failed'
        function codex {
            $command = $args -join ' '; $calls.Add($command); $global:LASTEXITCODE = 0
            if ($command -eq 'plugin list --json') {
                if ($case -eq 'inventory-failed') { $global:LASTEXITCODE = 1; return }
                if ($case -eq 'invalid') { return '{}' }
                if ($case -eq 'missing') { return '{"installed":[]}' }
                $version = if ($case -eq 'current') { '2' } else { '1' }
                ConvertTo-Json -InputObject @{ installed = @(@{ name = 'yunxing'; marketplaceName = 'yunxing'; version = $version }) } -Depth 4
            } elseif ($case -eq 'prerequisite-failed') { $global:LASTEXITCODE = 1 }
        }
        function git { $calls.Add('git ' + ($args -join ' ')); $global:LASTEXITCODE = if ($case -eq 'refresh-failed') { 1 } else { 0 } }
        1..2 | ForEach-Object { Invoke-Expression $codexBlock }
        $adds = @($calls | Where-Object { $_ -eq 'plugin add yunxing@yunxing' })
        $expected = if ($case -in @('stale', 'missing')) { 2 } else { 0 }
        if ($adds.Count -ne $expected) { throw "Codex ${case}: unexpected adds: $adds" }
        if ((Test-Path $cache) -eq ($case -eq 'stale')) { throw "Codex ${case}: unexpected cache removal" }
        "Codex ${case}: PASS"
    }
    $start = $source.IndexOf('    # Inspect launcher inventory')
    $end = $source.IndexOf("`n}", $start)
    $launcherBlock = $source.Substring($start, $end - $start)
    New-Item -ItemType Directory (Join-Path $DshHome 'profiles\dsh-tui') -Force | Out-Null
    '{}' | Set-Content (Join-Path $DshHome 'profiles\dsh-tui\package.json')
    foreach ($case in @('current', 'stale', 'version-prefix', 'launcher-failed', 'inventory-failed', 'invalid')) {
        $calls = [Collections.Generic.List[string]]::new()
        function npm { $global:LASTEXITCODE = if ($case -eq 'launcher-failed') { 1 } else { 0 }; '@deepseek-harness-tui/dsh-tui@2' }
        function dsh {
            $command = $args -join ' '; $calls.Add($command); $global:LASTEXITCODE = 0
            if ($command -match ' list --json$') {
                if ($case -eq 'inventory-failed') { $global:LASTEXITCODE = 1; return }
                if ($case -eq 'invalid') { return '{}' }
                $version = if ($case -eq 'current') { '2' } elseif ($case -eq 'version-prefix') { '20' } else { '1' }
                ConvertTo-Json -Depth 5 -InputObject @(@{ name = 'profile'; path = '/profile'; dependencies = @{ '@deepseek-harness-tui/dsh-tui' = @{ version = $version } } })
            }
        }
        1..2 | ForEach-Object { Invoke-Expression $launcherBlock }
        $adds = @($calls | Where-Object { $_ -match ' add ' })
        if ($adds.Count -ne $(if ($case -in @('stale', 'version-prefix')) { 2 } else { 0 })) { throw "TUI ${case}: unexpected adds" }
        "TUI launcher ${case}: PASS"
    }
} finally {
    $resolved = [IO.Path]::GetFullPath($fixture)
    if ($resolved.StartsWith([IO.Path]::GetTempPath(), [StringComparison]::OrdinalIgnoreCase)) { Remove-Item -LiteralPath $resolved -Recurse -Force }
}
