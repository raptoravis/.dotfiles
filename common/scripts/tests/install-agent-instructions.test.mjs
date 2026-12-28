import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { instructionFiles, installInstructions } from '../install-agent-instructions.mjs';

const script = fileURLToPath(new URL('../install-agent-instructions.mjs', import.meta.url));

test('replaces dangling instruction links without recreating their targets', t => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'agent-instruction-links-'));
    try {
        const agents = path.join(root, 'AGENTS.md');
        const target = path.join(root, 'removed', 'AGENTS.md');
        try {
            fs.symlinkSync(path.relative(root, target), agents, 'file');
        } catch (error) {
            if (process.platform !== 'win32' || error.code !== 'EPERM') throw error;
            t.skip('Creating symlinks requires Windows developer mode or elevation');
            return;
        }
        installInstructions([agents]);
        assert.equal(fs.lstatSync(agents).isSymbolicLink(), false);
        assert.equal(fs.existsSync(path.dirname(target)), false);
        const first = fs.readFileSync(agents, 'utf8');
        assert.match(first, /面向用户的叙述默认使用简体中文/);
        assert.doesNotMatch(first, /DOTFILES:GIT-AUTHORIZATION/);
        installInstructions([agents]);
        assert.equal(fs.readFileSync(agents, 'utf8'), first);

        fs.writeFileSync(agents, '# Existing instructions\n');
        const liveLink = path.join(root, 'CLAUDE.md');
        fs.symlinkSync(agents, liveLink, 'file');
        installInstructions([liveLink]);
        assert.equal(fs.lstatSync(liveLink).isSymbolicLink(), true);
        assert.ok(fs.readFileSync(agents, 'utf8').startsWith('# Existing instructions\n'));
        const updated = fs.readFileSync(agents, 'utf8');
        installInstructions([liveLink]);
        assert.equal(fs.readFileSync(agents, 'utf8'), updated);
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('creates global instructions, preserves existing content, and is idempotent', () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'agent-instructions-'));
    try {
        const agents = path.join(root, 'custom codex', 'AGENTS.md');
        const claude = path.join(root, 'custom claude', 'CLAUDE.md');
        fs.mkdirSync(path.dirname(claude), { recursive: true });
        const original = '\uFEFF# Existing instructions\r\nKeep this content without a trailing newline.';
        fs.writeFileSync(claude, original);
        const run = () => execFileSync(process.execPath, [script, agents, claude]);
        run();
        const first = [agents, claude].map(file => fs.readFileSync(file, 'utf8'));
        assert.ok(first[1].startsWith(`${original}\n\n`));
        for (const content of first) {
            assert.match(content, /面向用户的叙述默认使用简体中文/);
            assert.match(content, /先给结论与影响，再给行动、待决策和必要证据/);
            assert.match(content, /当用户要求使用真实浏览器时，优先使用 `ego-browser`。/);
            assert.doesNotMatch(content, /DOTFILES:GIT-AUTHORIZATION/);
            assert.doesNotMatch(content, /Do not commit or push unless the user explicitly requests that action/);
        }
        run();
        assert.deepEqual([agents, claude].map(file => fs.readFileSync(file, 'utf8')), first);
        fs.writeFileSync(agents, first[0].replace(/\n/g, '\r\n'));
        const crlf = fs.readFileSync(agents, 'utf8');
        run();
        assert.equal(fs.readFileSync(agents, 'utf8'), crlf);
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('strips retired git-authorization policy block while preserving surrounding content', () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'retired-agent-instructions-'));
    try {
        const retired = [
            '<!-- DOTFILES:GIT-AUTHORIZATION:START -->',
            '## Git commit and push authorization',
            '',
            'Do not commit or push unless the user explicitly requests that action.',
            '<!-- DOTFILES:GIT-AUTHORIZATION:END -->',
        ].join('\n');
        const startFile = path.join(root, 'start.md');
        fs.writeFileSync(startFile, `${retired}\n\n# Keep me\n`);
        installInstructions([startFile]);
        const startContent = fs.readFileSync(startFile, 'utf8');
        assert.ok(startContent.startsWith('# Keep me\n\n<!-- DOTFILES:GENERAL:START -->'));
        assert.doesNotMatch(startContent, /DOTFILES:GIT-AUTHORIZATION/);

        const middleFile = path.join(root, 'middle.md');
        const retiredCrlf = `  ${retired.replace(/\n/g, '\r\n')}  `;
        fs.writeFileSync(middleFile, `\uFEFF# Top\r\n\r\n${retiredCrlf}\r\n\r\n# Bottom\r\n`);
        installInstructions([middleFile]);
        const middleContent = fs.readFileSync(middleFile, 'utf8');
        assert.ok(middleContent.startsWith('\uFEFF# Top\r\n\r\n# Bottom\r\n\n'));
        assert.doesNotMatch(middleContent, /DOTFILES:GIT-AUTHORIZATION/);

        // Strip-only path when all active policies are already present
        const activeOnly = startContent.slice('# Keep me\n\n'.length);
        const endFile = path.join(root, 'end.md');
        fs.writeFileSync(endFile, `${activeOnly}\n${retired}\n`);
        installInstructions([endFile]);
        const endContent = fs.readFileSync(endFile, 'utf8');
        assert.equal(endContent, activeOnly);

        // File containing only BOM + retired block leaves no stray BOM or leading blank line
        const onlyFile = path.join(root, 'only.md');
        fs.writeFileSync(onlyFile, `\uFEFF${retired}\n`);
        installInstructions([onlyFile]);
        const onlyContent = fs.readFileSync(onlyFile, 'utf8');
        assert.equal(onlyContent, activeOnly);

        // Duplicate retired blocks, unclosed stray START, and inline mentions
        const edgeFile = path.join(root, 'edge.md');
        const inlineNote = 'Note: <!-- DOTFILES:GIT-AUTHORIZATION:START --> ... <!-- DOTFILES:GIT-AUTHORIZATION:END --> inline';
        fs.writeFileSync(
            edgeFile,
            `<!-- DOTFILES:GIT-AUTHORIZATION:START -->\n# Preserved note\n\n${retired}\n\n${inlineNote}\n\n${retired}\n\n${activeOnly}`,
        );
        installInstructions([edgeFile]);
        const edgeContent = fs.readFileSync(edgeFile, 'utf8');
        assert.equal(
            edgeContent,
            `<!-- DOTFILES:GIT-AUTHORIZATION:START -->\n# Preserved note\n\n${inlineNote}\n\n${activeOnly}`,
        );

        installInstructions([startFile, middleFile, endFile, onlyFile, edgeFile]);
        assert.equal(fs.readFileSync(startFile, 'utf8'), startContent);
        assert.equal(fs.readFileSync(middleFile, 'utf8'), middleContent);
        assert.equal(fs.readFileSync(endFile, 'utf8'), endContent);
        assert.equal(fs.readFileSync(onlyFile, 'utf8'), onlyContent);
        assert.equal(fs.readFileSync(edgeFile, 'utf8'), edgeContent);
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('all installed agents get policy in their default global files', () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'all-agent-instructions-'));
    try {
        const files = instructionFiles(root, {});
        assert.deepEqual(files.map(file => path.relative(root, file).split(path.sep).join('/')), [
            '.codex/AGENTS.md', '.claude/CLAUDE.md', '.dsh/AGENTS.md', '.agents/AGENTS.md',
            '.grok/AGENTS.md', '.config/opencode/AGENTS.md', '.omp/agent/AGENTS.md',
        ]);
        installInstructions(files);
        const contents = files.map(file => fs.readFileSync(file, 'utf8'));
        assert.equal(new Set(contents).size, 1);
        installInstructions(files);
        assert.deepEqual(files.map(file => fs.readFileSync(file, 'utf8')), contents);
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
    }
});

test('respects custom roots and OMP profile precedence', () => {
    const home = path.resolve('test-home');
    const env = Object.fromEntries([
        'CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'DSH_HOME', 'DSH_AGENTS_HOME', 'GROK_HOME',
        'XDG_CONFIG_HOME', 'PI_CODING_AGENT_DIR',
    ].map(key => [key, path.join(home, key)]));
    const files = instructionFiles(home, env);
    assert.deepEqual(files, [
        path.join(env.CODEX_HOME, 'AGENTS.md'), path.join(env.CLAUDE_CONFIG_DIR, 'CLAUDE.md'),
        path.join(env.DSH_HOME, 'AGENTS.md'), path.join(env.DSH_AGENTS_HOME, 'AGENTS.md'),
        path.join(env.GROK_HOME, 'AGENTS.md'), path.join(env.XDG_CONFIG_HOME, 'opencode', 'AGENTS.md'),
        path.join(env.PI_CODING_AGENT_DIR, 'AGENTS.md'),
    ]);
    const named = { ...env, PI_CONFIG_DIR: '.custom-omp', OMP_PROFILE: 'work', PI_PROFILE: 'legacy' };
    assert.equal(instructionFiles(home, named).at(-1), path.join(home, '.custom-omp/profiles/work/agent/AGENTS.md'));
    assert.equal(instructionFiles(home, { ...named, OMP_PROFILE: '' }).at(-1), files.at(-1));
    assert.equal(instructionFiles(home, { ...named, OMP_PROFILE: undefined }).at(-1),
        path.join(home, '.custom-omp/profiles/legacy/agent/AGENTS.md'));
    assert.throws(() => instructionFiles(home, { OMP_PROFILE: '../outside' }), /Invalid OMP profile/);
    const runtimeDir = path.join(home, 'runtime-resolved-omp');
    assert.equal(instructionFiles(home, env, runtimeDir).at(-1), path.join(runtimeDir, 'AGENTS.md'));
});
