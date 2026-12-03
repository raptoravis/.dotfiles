import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';

const root = path.resolve(import.meta.dirname, '../../..');
const bash = process.env.TEST_BASH || (process.platform === 'win32' ? 'C:/Program Files/Git/bin/bash.exe' : 'bash');
const quote = value => `'${value.replaceAll("'", "'\\''")}'`;
const slice = (s, start, end) => s.slice(s.indexOf(start), s.indexOf(end, s.indexOf(start)));
for (const platform of ['mac', 'linux']) {
    test(`${platform}: native plugin command traces, two runs per fixture`, t => {
        const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'plugin-trace-'));
        t.after(() => fs.rmSync(temp, { recursive: true, force: true }));
        const source = fs.readFileSync(path.join(root, `install-${platform}.sh`), 'utf8');
        const block = slice(source, 'plugin_state() {', '# Apply local policy');
        const dsh = slice(source, 'dsh_plugins_install_or_update() {', '\n}\n') + '\n}';
        for (const scenario of ['current', 'disabled', 'project-only', 'local-only', 'null-dependencies', 'stale-claude', 'stale-codex', 'missing', 'inventory-failed', 'invalid', 'remote-failed', 'prerequisite-failed', 'outdated-failed']) {
            const fixture = path.join(temp, scenario);
            fs.mkdirSync(path.join(fixture, 'yunxing/.git'), { recursive: true });
            fs.mkdirSync(path.join(fixture, 'yunxing/.codex-plugin'), { recursive: true });
            fs.writeFileSync(path.join(fixture, 'yunxing/.codex-plugin/plugin.json'), '{"name":"yunxing","version":"2"}');
            const catalogs = [];
            for (const name of ['yunxing', 'claude-hud']) {
                const location = path.join(fixture, 'catalog', name);
                fs.mkdirSync(path.join(location, '.claude-plugin'), { recursive: true });
                fs.writeFileSync(path.join(location, '.claude-plugin/marketplace.json'), JSON.stringify({ plugins: [{ name, source: './' }] }));
                fs.writeFileSync(path.join(location, '.claude-plugin/plugin.json'), JSON.stringify({ name, version: '2' }));
                catalogs.push({ name, installLocation: location });
            }
            fs.writeFileSync(path.join(fixture, 'catalogs.json'), JSON.stringify(catalogs));
            fs.writeFileSync(path.join(fixture, 'claude.json'), scenario === 'invalid' ? '{}' : JSON.stringify(scenario === 'missing' ? [] :
                ['yunxing', 'claude-hud'].map(name => ({ id: `${name}@${name}`, scope: scenario === 'project-only' ? 'project' : scenario === 'local-only' ? 'local' : 'user', enabled: scenario !== 'disabled',
                    version: scenario === 'stale-claude' && name === 'yunxing' ? '1' : '2' }))));
            fs.writeFileSync(path.join(fixture, 'codex.json'), scenario === 'invalid' ? '{}' : JSON.stringify({ installed: scenario === 'missing' ? [] :
                [{ name: 'yunxing', marketplaceName: 'yunxing', version: ['stale-codex', 'prerequisite-failed'].includes(scenario) ? '1' : '2' }] }));
            fs.mkdirSync(path.join(fixture, 'opencode'), { recursive: true });
            fs.writeFileSync(path.join(fixture, 'opencode/opencode.json'), scenario === 'invalid' ? '{' : JSON.stringify({ plugins:
                scenario === 'missing' ? [] : ['github:raptoravis/yunxing#main'] }));
            const trace = path.join(fixture, 'trace');
            const setup = `set -euo pipefail
DOTFILES_DIR=${quote(root.replaceAll('\\', '/'))}
source "$DOTFILES_DIR/common/scripts/install-filesystem.sh"
fixture=${quote(fixture.replaceAll('\\', '/'))}
trace=${quote(trace.replaceAll('\\', '/'))}
scenario=${quote(scenario)}
export XDG_DATA_HOME="$fixture" XDG_CONFIG_HOME="$fixture"
export DSH_HOME="$fixture/dsh"
IS_WSL=0
log() { :; }; warn() { printf '%s\\n' "$*" >&2; }
cmd_exists_local() { command -v "$1" >/dev/null; }
git() { echo "git $*" >> "$trace"; [ "$scenario" != remote-failed ]; }
claude() {
  echo "claude $*" >> "$trace"
  case "$*" in
    'plugin marketplace list --json') cat "$fixture/catalogs.json" ;;
    'plugin list --json') [ "$scenario" != inventory-failed ] && cat "$fixture/claude.json" ;;
  esac
}


codex() {
  echo "codex $*" >> "$trace"
  case "$*" in
    'plugin list --json') [ "$scenario" != inventory-failed ] && cat "$fixture/codex.json" ;;
    'plugin marketplace add raptoravis/yunxing') [ "$scenario" != prerequisite-failed ] ;;
  esac
}
opencode() { echo "opencode $*" >> "$trace"; if [ "$*" = --version ]; then echo 2.0.0; fi; }
dsh() {
  echo "dsh $*" >> "$trace"
  case "$*" in
    *' list --json')
      [ "$scenario" != inventory-failed ] || return 2
      if [ "$scenario" = null-dependencies ]; then echo '[{"name":"profile","path":"/profile","dependencies":null}]';
      elif [ "$scenario" = invalid ]; then echo 'invalid inventory';
      elif [ "$scenario" = missing ]; then echo '[{"name":"profile","path":"/profile"}]';
      else echo '[{"name":"profile","path":"/profile","dependencies":{"yunxing":{"version":"2"}}}]'; fi ;;
  esac
}
pnpm() {
  echo "pnpm $*" >> "$trace"
  echo '{}'
  [ "$scenario" != outdated-failed ] || return 2
}
dsh_plugin_name() { echo yunxing; }
dsh_plugin_failure_reason() { :; }
`;
            const run = spawnSync(bash, ['--noprofile', '--norc', '-s'], {
                cwd: root, input: setup + '\nfor pass in 1 2; do\n' + block + '\n' + dsh + '\n' +
                    `dsh_plugins_install_or_update dsh-tui ${platform === 'mac' ? 'dsh ' : ''}github:raptoravis/yunxing\ndone\n`,
                encoding: 'utf8', timeout: 30000,
            });
            assert.equal(run.status, 0, `${scenario}: ${run.stderr}\n${run.stdout}`);
            const commands = fs.readFileSync(trace, 'utf8').trim().split('\n');
            const mutations = commands.filter(x => /^(claude|codex|opencode|dsh) plugin (install|add|update) /.test(x) || /^dsh plugin --profile \S+ (add|update) /.test(x));
            const expected = scenario === 'stale-claude' || scenario === 'stale-codex' ? 2 : scenario === 'missing' ? 10 : 0;
            assert.equal(mutations.length, expected, `${scenario}: ${mutations.join('\n')}`);
            if (scenario === 'stale-claude') assert.ok(mutations.every(x => x === 'claude plugin update yunxing@yunxing --scope user'));
            if (scenario === 'stale-codex') assert.ok(mutations.every(x => x === 'codex plugin add yunxing@yunxing'));
            if (scenario === 'remote-failed') assert.ok(commands.filter(x => x.startsWith('git ')).every(x => !x.includes('clone')));
        }
    });
}

test('Grok native commands use source metadata and exact git revisions', t => {
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'grok-trace-'));
    t.after(() => fs.rmSync(temp, { recursive: true, force: true }));
    const runner = path.join(temp, 'state.mjs');
    fs.writeFileSync(runner, `import fs from 'node:fs';
import { grokState } from ${JSON.stringify(pathToFileURL(path.join(root, 'common/scripts/plugin-install-state.mjs')).href)};
try {
    console.log(grokState(JSON.parse(fs.readFileSync(0, 'utf8')), args => {
        fs.appendFileSync(process.env.TRACE, 'git ' + JSON.stringify(args) + '\\n');
        if (args[0] === '-C') return 'a'.repeat(40);
        if (process.env.SCENARIO === 'remote-failed') throw new Error('mock remote unavailable');
        return (process.env.SCENARIO === 'stale' ? 'b' : 'a').repeat(40) + '\\tHEAD';
    }));
} catch (error) { console.error(error.message); process.exitCode = 2; }
`);
    for (const platform of ['mac', 'linux', 'windows']) {
        const source = fs.readFileSync(path.join(root, `install-${platform}.${platform === 'windows' ? 'ps1' : 'sh'}`), 'utf8');
        const grokSection = source.slice(source.indexOf('# Grok Build —'));
        const start = grokSection.indexOf(platform === 'windows' ? 'if (Test-Cmd grok)' : 'if command -v grok');
        const block = grokSection.slice(start, grokSection.indexOf(platform === 'windows' ? '\n}' : '\nfi', start) + (platform === 'windows' ? 2 : 3));
        for (const scenario of ['current', 'stale', 'missing', 'remote-failed']) {
            const trace = path.join(temp, `${platform}-${scenario}.trace`);
            const inventory = path.join(temp, 'inventory.json');
            fs.writeFileSync(inventory, JSON.stringify(scenario === 'missing' ? [] : [{ status: 'installed', name: 'yunxing',
                repo_key: 'yunxing-b352da30', version: '2.1.0', path: 'C:\\Users\\rapto\\.grok\\installed-plugins\\yunxing-b352da30',
                source: 'https://github.com/raptoravis/yunxing', marketplace: null }]));
            const env = { ...process.env, TRACE: trace, SCENARIO: scenario, GROK_INVENTORY: inventory, STATE_RUNNER: runner };
            const setup = platform === 'windows' ? `
$ErrorActionPreference = 'Stop'
function Test-Cmd { return $true }
function Write-Warn2 { }
function Get-PluginInstallState ($Operation, $InputText) {
    $result = $InputText | node $env:STATE_RUNNER
    if ($LASTEXITCODE -ne 0) { throw 'Unknown state' }
    return $result
}
function grok {
    Add-Content -LiteralPath $env:TRACE -Value ('grok ' + ($args -join ' '))
    $global:LASTEXITCODE = 0
    if (($args -join ' ') -eq 'plugin list --json') { Get-Content -Raw $env:GROK_INVENTORY }
}
` : `set -euo pipefail
log() { :; }; warn() { :; }
plugin_state() { node "$STATE_RUNNER"; }
grok() { echo "grok $*" >> "$TRACE"; if [ "$*" = 'plugin list --json' ]; then cat "$GROK_INVENTORY"; fi; }
`;
            const script = setup + (platform === 'windows' ? `\n1..2 | ForEach-Object {\n${block}\n}\n` : `\nfor pass in 1 2; do\n${block}\ndone\n`);
            let run;
            if (platform === 'windows') {
                const file = path.join(temp, 'trace.ps1'); fs.writeFileSync(file, script);
                run = spawnSync('pwsh', ['-NoProfile', '-File', file], { env, encoding: 'utf8', timeout: 10000 });
            } else run = spawnSync(bash, ['--noprofile', '--norc', '-s'], { env, input: script, encoding: 'utf8', timeout: 10000 });
            assert.equal(run.status, 0, `${platform}/${scenario}: ${run.stderr}`);
            const commands = fs.readFileSync(trace, 'utf8').trim().split(/\r?\n/);
            assert.equal(commands.filter(c => c === 'grok plugin list --json').length, 2);
            const mutations = commands.filter(c => /^grok plugin (update|install) /.test(c));
            assert.deepEqual(mutations, scenario === 'stale' ? Array(2).fill('grok plugin update yunxing') :
                scenario === 'missing' ? Array(2).fill('grok plugin install raptoravis/yunxing --trust') : []);
            if (scenario !== 'missing') assert.equal(commands.filter(c => c.startsWith('git ["ls-remote"')).length, 2);
        }
    }
});

test('both Makefile shell tasks skip git clone for existing Oh My Zsh destinations', t => {
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'zsh-clone-trace-'));
    t.after(() => fs.rmSync(temp, { recursive: true, force: true }));
    const makefile = fs.readFileSync(path.join(root, 'Makefile.toml'), 'utf8');
    for (const task of ['mac-tools', 'linux-tools']) {
        const section = makefile.split(`[tasks.${task}]`)[1].split('\n[tasks.')[0];
        const commands = section.split('\n').filter(line => line.includes('git clone') && line.includes('/custom/plugins/'))
            .map(line => JSON.parse(line.trim().replace(/,$/, '')));
        assert.equal(commands.length, 4);
        const taskRoot = path.join(temp, task);
        for (const name of ['fzf-tab', 'zsh-autosuggestions', 'zsh-syntax-highlighting', 'zsh-completions'])
            fs.mkdirSync(path.join(taskRoot, '.config/zsh/ohmyzsh/custom/plugins', name), { recursive: true });
        const trace = path.join(temp, `${task}.trace`);
        const input = `set -euo pipefail\nfixture=${quote(taskRoot.replaceAll('\\', '/'))}\ntrace=${quote(trace.replaceAll('\\', '/'))}\ngit() { echo "git $*" >> "$trace"; }\n` +
            'for pass in 1 2; do\n' + commands.join('\n').replaceAll('$HOME', '$fixture') + '\ndone\n';
        const run = spawnSync(bash, ['--noprofile', '--norc', '-s'], { input, encoding: 'utf8', timeout: 10000 });
        assert.equal(run.status, 0, `${task}: ${run.stderr}`);
        assert.equal(fs.existsSync(trace), false, `${task}: existing destinations invoked git clone`);
    }
});

test('TUI launcher sync compares complete versions on both shell platforms', t => {
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'tui-version-trace-'));
    t.after(() => fs.rmSync(temp, { recursive: true, force: true }));
    fs.mkdirSync(path.join(temp, 'profiles/dsh-tui'), { recursive: true });
    fs.writeFileSync(path.join(temp, 'profiles/dsh-tui/package.json'), '{}');
    for (const platform of ['mac', 'linux']) {
        const source = fs.readFileSync(path.join(root, `install-${platform}.sh`), 'utf8');
        const start = source.indexOf('  # Inspect launcher inventory');
        const block = source.slice(start, source.indexOf('\n  fi', source.indexOf('dsh plugin --profile dsh-tui add', start)) + 5);
        for (const installed of ['0.2.1', '0.2.10', 'launcher-failed']) {
            const trace = path.join(temp, `${platform}-${installed}.trace`);
            fs.writeFileSync(trace, '');
            const inventory = JSON.stringify([{ name: 'profile', path: '/profile', dependencies: {
                '@deepseek-harness-tui/dsh-tui': { version: installed },
            } }]);
            const input = `set -euo pipefail
export DSH_HOME=${quote(temp.replaceAll('\\', '/'))}
trace=${quote(trace.replaceAll('\\', '/'))}
log() { :; }; warn() { printf '%s\\n' \"$*\" >&2; }
npm() { echo '@deepseek-harness-tui/dsh-tui@0.2.1'; if [ ${quote(installed)} = launcher-failed ]; then return 1; fi; }
plugin_state() { node ${quote(path.join(root, 'common/scripts/plugin-install-state.mjs').replaceAll('\\', '/'))} "$@"; }
dsh() {
  echo "dsh $*" >> "$trace"
  if [ "$*" = 'plugin --profile dsh-tui list --json' ]; then printf '%s' ${quote(inventory)}; fi
}
for pass in 1 2; do
${block}
done
`;
            const run = spawnSync(bash, ['--noprofile', '--norc', '-s'], { input, encoding: 'utf8', timeout: 10000 });
            assert.equal(run.status, 0, `${platform}/${installed}: ${run.stderr}`);
            if (installed === 'launcher-failed') assert.match(run.stderr, /npm launcher inventory failed/);
            const mutations = fs.readFileSync(trace, 'utf8').trim().split('\n').filter(x => x.includes(' add '));
            assert.deepEqual(mutations, installed === '0.2.10' ? Array(2).fill('dsh plugin --profile dsh-tui add @deepseek-harness-tui/dsh-tui@0.2.1') : []);
        }
    }
});
