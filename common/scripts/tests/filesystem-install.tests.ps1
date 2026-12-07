$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../install-filesystem.ps1')
$fixture = Join-Path ([IO.Path]::GetTempPath()) ('filesystem-fixture-' + [guid]::NewGuid())
$script:trace = [Collections.Generic.List[string]]::new()
$savedProfile = $env:USERPROFILE
function Assert($condition, $message) { if (-not $condition) { throw $message } }
try {
    New-Item -ItemType Directory -Path $fixture | Out-Null
    foreach ($name in @('target', 'old', 'ordinary', 'checkout/.git')) {
        New-Item -ItemType Directory -Path (Join-Path $fixture $name) -Force | Out-Null
    }
    $target = Join-Path $fixture 'target'
    $link = Join-Path $fixture 'link'
    Set-Content (Join-Path $fixture 'ordinary/marker') marker
    Set-Content (Join-Path $fixture 'checkout/local-edit') marker
    Assert (Set-SkillLink -Target $target -Path $link) 'create failed'
    $created = (Get-Item -LiteralPath $link -Force).CreationTimeUtc
    Assert (Set-SkillLink -Target $target -Path $link) 'identical link failed'
    Assert (Set-SkillLink -Target $target -Path $link) 'repeated identical link failed'
    Assert ((Get-Item -LiteralPath $link -Force).CreationTimeUtc -eq $created) 'identical link mutated'
    $wrong = Join-Path $fixture 'wrong'
    New-Item -ItemType Junction -Path $wrong -Target (Join-Path $fixture 'old') | Out-Null
    Assert (Set-SkillLink -Target $target -Path $wrong) 'wrong link failed'
    Assert (Test-Path (Join-Path $fixture 'old')) 'link target was removed'
    $dangling = Join-Path $fixture 'dangling'
    $missing = Join-Path $fixture 'missing'
    New-Item -ItemType Directory -Path $missing | Out-Null
    New-Item -ItemType Junction -Path $dangling -Target $missing | Out-Null
    [IO.Directory]::Delete($missing)
    Assert (Set-SkillLink -Target $target -Path $dangling) 'dangling link failed'
    Assert (-not (Set-SkillLink -Target $target -Path (Join-Path $fixture 'ordinary'))) 'directory collision accepted'
    Assert ((Get-Content (Join-Path $fixture 'ordinary/marker')) -eq 'marker') 'collision marker removed'
    # Execute the real ego-browser call site twice, not just the link helper.
    $env:USERPROFILE = Join-Path $fixture 'profile'
    $DshHome = Join-Path $env:USERPROFILE '.dsh'
    $sourceSkill = Join-Path $env:USERPROFILE '.claude/skills/ego-browser'
    $managedSkill = Join-Path $env:USERPROFILE '.gemini/config/skills/ego-browser'
    New-Item -ItemType Directory -Force -Path $sourceSkill, $managedSkill | Out-Null
    Set-Content (Join-Path $sourceSkill 'SKILL.md') source
    Set-Content (Join-Path $managedSkill 'SKILL.md') managed
    function Write-Step ($text) { }
    function Write-Warn2 ($text) { }
    $bootstrap = Get-Content (Join-Path $PSScriptRoot '../../../install-windows.ps1') -Raw -Encoding UTF8
    $start = $bootstrap.IndexOf('$ClaudeEgoBrowser =')
    $end = $bootstrap.IndexOf('# DeepSeek Harness Desktop ships', $start)
    $egoBlock = [scriptblock]::Create($bootstrap.Substring($start, $end - $start))
    & $egoBlock
    $egoLink = Join-Path $DshHome 'skills/ego-browser'
    $egoCreated = (Get-Item -LiteralPath $egoLink -Force).CreationTimeUtc
    & $egoBlock
    Assert ((Get-Item -LiteralPath $egoLink -Force).CreationTimeUtc -eq $egoCreated) 'ego call site recreated identical link'
    Assert ((Get-Content (Join-Path $managedSkill 'SKILL.md')) -eq 'managed') 'ego call site changed managed copy'
    function global:git {
        $script:trace.Add(($args -join ' '))
        if ($args[0] -eq 'clone') {
            New-Item -ItemType Directory -Path (Join-Path $args[-1] '.git') -Force | Out-Null
            $global:LASTEXITCODE = 0
        } else { $global:LASTEXITCODE = 1 }
    }
    Assert (-not (Update-SkillCheckout -Url url -Destination (Join-Path $fixture 'checkout'))) 'failed pull accepted'
    Assert ((Get-Content (Join-Path $fixture 'checkout/local-edit')) -eq 'marker') 'checkout marker removed'
    Assert (-not (Update-SkillCheckout -Url url -Destination (Join-Path $fixture 'ordinary'))) 'checkout collision accepted'
    Assert (Update-SkillCheckout -Url url -Destination (Join-Path $fixture 'new')) 'clone failed'
    Assert (-not (Update-SkillCheckout -Url url -Destination (Join-Path $fixture 'new'))) 'second clone expected pull failure'
    Assert (@($script:trace | Where-Object { $_ -like 'clone *' }).Count -eq 1) 'cloned repeatedly'
    $skillsJson = Join-Path $fixture 'agy/skills.json'
    Assert (Register-AgySkillEntries -Paths @('~/.local/share/yunxing/skills/productivity') -ConfigPath $skillsJson) 'create skills.json failed'
    $skillsCreated = (Get-Item -LiteralPath $skillsJson).LastWriteTimeUtc
    Assert (Register-AgySkillEntries -Paths @('~/.local/share/yunxing/skills/productivity') -ConfigPath $skillsJson) 'idempotent skills.json failed'
    Assert ((Get-Item -LiteralPath $skillsJson).LastWriteTimeUtc -eq $skillsCreated) 'idempotent skills.json mutated'
    '{"inherits":[{"path":"~/shared.json"}],"entries":[{"path":"~/custom"}]}' | Set-Content -LiteralPath $skillsJson -Encoding UTF8
    Assert (Register-AgySkillEntries -Paths @('~/custom', '~/.local/share/yunxing/skills/engineering') -ConfigPath $skillsJson) 'merge skills.json failed'
    $merged = Get-Content -LiteralPath $skillsJson -Raw | ConvertFrom-Json
    Assert ($merged.inherits.Count -eq 1 -and $merged.inherits[0].path -eq '~/shared.json') 'inherits not preserved'
    Assert ($merged.entries.Count -eq 2 -and $merged.entries[1].path -eq '~/.local/share/yunxing/skills/engineering') 'entries merge unexpected'
    'not-json' | Set-Content -LiteralPath $skillsJson -Encoding UTF8
    Assert (-not (Register-AgySkillEntries -Paths @('~/x') -ConfigPath $skillsJson)) 'corrupt skills.json accepted'
    Write-Host 'filesystem PowerShell fixtures passed'
} finally {
    $env:USERPROFILE = $savedProfile
    Remove-Item Function:\git -ErrorAction SilentlyContinue
    # Delete only this verified temporary test directory after removing link entries.
    if ([IO.Path]::GetFullPath($fixture).StartsWith([IO.Path]::GetFullPath([IO.Path]::GetTempPath()))) {
        Get-ChildItem -LiteralPath $fixture -Force -ErrorAction SilentlyContinue | Where-Object LinkType | ForEach-Object {
            [IO.Directory]::Delete($_.FullName)
        }
        Remove-Item -LiteralPath $fixture -Recurse -Force -ErrorAction SilentlyContinue
    }
}
