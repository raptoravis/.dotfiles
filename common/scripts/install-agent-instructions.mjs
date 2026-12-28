#!/usr/bin/env node
// Remove retired managed policy blocks and append missing ones without altering other user instructions.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';

export function instructionFiles(home = os.homedir(), env = process.env, resolvedOmpDir) {
    // dsh, dst (dsh-tui), and Desktop share both global instruction roots.
    // https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/context/agent-instructions/README.md
    // https://dev.opencode.ai/v2/docs/instructions/
    // https://omp.sh/docs/env and https://omp.sh/docs/context-files
    const ompRoot = path.join(home, env.PI_CONFIG_DIR || '.omp');
    const profile = (env.OMP_PROFILE ?? env.PI_PROFILE ?? '').trim();
    const namedProfile = profile && profile !== 'default';
    if (namedProfile && (!/^[a-z0-9][a-z0-9._-]{0,63}$/.test(profile) || profile.endsWith('.')
        || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)/i.test(profile))) {
        throw new Error(`Invalid OMP profile: ${profile}`);
    }
    const ompDir = namedProfile
        ? path.join(ompRoot, 'profiles', profile, 'agent')
        : env.PI_CODING_AGENT_DIR || path.join(ompRoot, 'agent');
    return [...new Set([
        path.join(env.CODEX_HOME || path.join(home, '.codex'), 'AGENTS.md'),
        path.join(env.CLAUDE_CONFIG_DIR || path.join(home, '.claude'), 'CLAUDE.md'),
        path.join(env.DSH_HOME || path.join(home, '.dsh'), 'AGENTS.md'),
        path.join(env.DSH_AGENTS_HOME || path.join(home, '.agents'), 'AGENTS.md'),
        path.join(env.GROK_HOME || path.join(home, '.grok'), 'AGENTS.md'),
        path.join(env.XDG_CONFIG_HOME || path.join(home, '.config'), 'opencode', 'AGENTS.md'),
        path.join(resolvedOmpDir || ompDir, 'AGENTS.md'),
    ])];
}

const policies = [
    [
        '<!-- DOTFILES:GENERAL:START -->',
        '# general',
        '',
        '## 沟通',
        '',
        '- 面向用户的叙述默认使用简体中文；代码、命令、配置键、API 名称和技术标识保持英文。',
        '- 先给结论与影响，再给行动、待决策和必要证据；没有对应内容就省略。',
        '- 默认使用简洁、连贯的段落；只有并列、步骤或比较确实更清楚时才使用列表或表格。',
        '- 明确区分确定事实、合理判断和未知信息；只保留有助于理解结论、判断风险或复现结果的技术细节。',
        '<!-- DOTFILES:GENERAL:END -->',
    ].join('\n'),
    [
        '<!-- DOTFILES:REAL-BROWSER:START -->',
        '## 真实浏览器',
        '',
        '- 当用户要求使用真实浏览器时，优先使用 `ego-browser`。',
        '<!-- DOTFILES:REAL-BROWSER:END -->',
    ].join('\n'),
];

function escapeRegExp(value) {
    return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

const removedPolicyPatterns = ['GIT-AUTHORIZATION'].map(name => {
    const escaped = escapeRegExp(name);
    const start = `<!-- DOTFILES:${escaped}:START -->`;
    const end = `<!-- DOTFILES:${escaped}:END -->`;
    return new RegExp(`^[ \\t]*${start}(?:(?!${start})[\\s\\S])*?${end}[ \\t]*(?=\\r?$)`, 'm');
});

function stripRemovedPolicies(text) {
    const bom = text.startsWith('\uFEFF') ? '\uFEFF' : '';
    let body = text.slice(bom.length);
    let changed = false;
    for (const pattern of removedPolicyPatterns) {
        for (;;) {
            const match = pattern.exec(body);
            if (!match) break;
            changed = true;
            const before = body.slice(0, match.index);
            const after = body.slice(match.index + match[0].length);
            const eol = (match[0].includes('\r\n') || before.includes('\r\n') || after.includes('\r\n'))
                ? '\r\n'
                : '\n';

            const trailing = /(?:\r?\n)+$/.exec(before);
            const leading = /^(?:\r?\n)+/.exec(after);
            const nBefore = trailing ? trailing[0].split('\n').length - 1 : 0;
            const nAfter = leading ? leading[0].split('\n').length - 1 : 0;
            const beforeStripped = trailing ? before.slice(0, trailing.index) : before;
            const afterStripped = leading ? after.slice(leading[0].length) : after;

            if (!beforeStripped && !afterStripped) {
                body = '';
            } else if (!beforeStripped) {
                body = afterStripped;
            } else if (!afterStripped) {
                body = beforeStripped + (nBefore || nAfter ? eol : '');
            } else {
                const sep = (nBefore || nAfter) ? eol.repeat(Math.min(2, Math.max(nBefore, nAfter))) : '';
                body = `${beforeStripped}${sep}${afterStripped}`;
            }
        }
    }
    if (!changed) return text;
    return body ? `${bom}${body}` : '';
}

export function installInstructions(files) {
    for (const file of files) {
        const exists = fs.existsSync(file);
        // Legacy Dotter deployments may leave links to removed repo instruction files.
        // Replace only dangling links; keep following links with existing targets.
        if (!exists && fs.lstatSync(file, { throwIfNoEntry: false })?.isSymbolicLink()) {
            fs.unlinkSync(file);
        }
        const existing = exists ? fs.readFileSync(file, 'utf8') : '';
        const cleaned = stripRemovedPolicies(existing);
        const normalized = cleaned.replace(/\r\n/g, '\n');
        const missing = policies.filter(policy => !normalized.includes(policy));
        if (cleaned === existing && missing.length === 0) continue;
        fs.mkdirSync(path.dirname(file), { recursive: true });
        if (cleaned !== existing) {
            const separator = missing.length > 0 && cleaned ? (cleaned.endsWith('\n') ? '\n' : '\n\n') : '';
            const payload = missing.length > 0 ? `${separator}${missing.join('\n\n')}\n` : '';
            fs.writeFileSync(file, `${cleaned}${payload}`, 'utf8');
        } else {
            const separator = existing ? (existing.endsWith('\n') ? '\n' : '\n\n') : '';
            fs.appendFileSync(file, `${separator}${missing.join('\n\n')}\n`, 'utf8');
        }
    }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
    const args = process.argv.slice(2);
    if (args.length === 1 && args[0] === '--all') {
        // Prefer omp's own resolver for profiles and platform-specific path migration.
        let ompDir;
        try {
            ompDir = execFileSync('omp', ['config', 'path'], {
                encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], timeout: 10000,
            }).trim();
            if (!path.isAbsolute(ompDir)) throw new Error('omp returned a non-absolute config path');
        } catch {
            ompDir = undefined; // Fresh install without omp on PATH: use documented defaults.
        }
        installInstructions(instructionFiles(os.homedir(), process.env, ompDir));
    } else {
        installInstructions(args);
    }
}
