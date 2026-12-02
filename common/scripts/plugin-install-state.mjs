// Shared metadata decisions only. Callers must check command exit status first.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';

const object = v => v !== null && typeof v === 'object' && !Array.isArray(v);
const string = v => typeof v === 'string' && v.trim().length > 0;
function requireState(ok, message) { if (!ok) throw new Error(message); }
function array(v, valid) {
    requireState(Array.isArray(v) && v.every(x => object(x) && valid(x)), 'Unexpected inventory shape');
    return v;
}
function unique(rows) { requireState(rows.length <= 1, 'Ambiguous installed state'); return rows[0]; }
export function compare(installed, target) {
    requireState(string(target) && target !== 'unknown', 'Unavailable target version');
    if (!installed) return 'missing';
    requireState(string(installed.version) && installed.version !== 'unknown', 'Unavailable installed version');
    return installed.version === target ? 'current' : 'stale';
}
export function marketplace(rows, name) {
    return unique(array(rows, x => string(x.name)).filter(x => x.name === name));
}
export function claudeVersion(rows, name) {
    const entry = marketplace(rows, name);
    requireState(entry && string(entry.installLocation), 'Unavailable marketplace location');
    const catalog = JSON.parse(fs.readFileSync(path.join(entry.installLocation, '.claude-plugin/marketplace.json'), 'utf8'));
    const plugin = unique(array(catalog.plugins, x => string(x.name)).filter(x => x.name === name));
    requireState(plugin && string(plugin.source) && plugin.source.startsWith('./'), 'Unsupported catalog source');
    const root = path.resolve(entry.installLocation);
    const source = path.resolve(root, plugin.source);
    requireState(source === root || source.startsWith(root + path.sep), 'Catalog source outside marketplace');
    const manifest = JSON.parse(fs.readFileSync(path.join(source, '.claude-plugin/plugin.json'), 'utf8'));
    requireState(manifest.name === name && string(manifest.version), 'Invalid plugin manifest');
    return manifest.version;
}
export function claudeState(rows, name, version) {
    const matching = array(rows, x => string(x.id) && string(x.scope)).filter(x => x.id === `${name}@${name}`);
    const installed = unique(matching.filter(x => x.scope === 'user'));
    requireState(installed || matching.length === 0,
        `${name} exists only at non-user scope; preserving scope and skipping user install`);
    return compare(installed, version);
}
export function codexState(data, manifestPath) {
    requireState(object(data), 'Unexpected Codex inventory');
    const rows = array(data.installed, x => string(x.name) && string(x.marketplaceName));
    const installed = unique(rows.filter(x => x.name === 'yunxing' && x.marketplaceName === 'yunxing'));
    const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
    requireState(manifest.name === 'yunxing', 'Invalid Codex manifest');
    const state = compare(installed, manifest.version);
    // Codex's native add unconditionally enables the plugin. Fail closed until
    // it offers an update operation that can retain an explicitly disabled state.
    requireState(!(state === 'stale' && installed.enabled === false),
        'Codex add would enable the disabled plugin; preserving its current install');
    return state;
}
export function openCodeState(filename) {
    let config;
    try { config = JSON.parse(fs.readFileSync(filename, 'utf8')); }
    catch (e) { if (e.code === 'ENOENT') return 'missing'; throw e; }
    requireState(object(config) && (config.plugins === undefined ||
        (Array.isArray(config.plugins) && config.plugins.every(string))), 'Unexpected OpenCode config');
    const target = 'github:raptoravis/yunxing#main';
    const next = { ...config };
    delete next.plugin;
    if (next.plugins) next.plugins = [...new Set(next.plugins.filter(s =>
        !((s.startsWith('yunxing') || s.includes('raptoravis/yunxing')) && s !== target)))];
    if (JSON.stringify(next) !== JSON.stringify(config)) fs.writeFileSync(filename, JSON.stringify(next, null, 2) + '\n');
    return next.plugins?.includes(target) ? 'current' : 'missing';
}
export function outdatedState(data, status) {
    requireState((status === 0 || status === 1) && object(data) &&
        Object.values(data).every(x => object(x) && string(x.current) && string(x.latest)), 'Invalid pnpm outdated status');
    return Object.keys(data).join('\n');
}
export function dshInventory(text) {
    const rows = JSON.parse(text);
    requireState(Array.isArray(rows) && rows.length === 1 && object(rows[0]) &&
        string(rows[0].name) && string(rows[0].path), 'Unrecognized DSH inventory');
    const deps = Object.hasOwn(rows[0], 'dependencies') ? rows[0].dependencies : {};
    requireState(object(deps) && Object.entries(deps).every(([name, value]) =>
        string(name) && object(value) && string(value.version)), 'Invalid DSH dependencies');
    return Object.entries(deps).map(([name, value]) => `${name}@${value.version}`).join('\n');
}
export function grokState(rows, git = args => execFileSync('git', args, {
    encoding: 'utf8', timeout: 30000, stdio: ['ignore', 'pipe', 'inherit'], env: { ...process.env, GIT_TERMINAL_PROMPT: '0' },
}).trim()) {
    const configuredSource = 'https://github.com/raptoravis/yunxing';
    const source = row => typeof row.source === 'string' ? row.source.replace(/\.git$/, '') : null;
    const installed = unique(array(rows, x => string(x.name) && string(x.repo_key))
        .filter(x => x.name === 'yunxing' || source(x) === configuredSource));
    if (!installed) return 'missing';
    requireState(installed.name === 'yunxing' && source(installed) === configuredSource &&
        installed.status === 'installed' && string(installed.path), 'Unknown Grok source');
    const head = git(['-C', installed.path, 'rev-parse', 'HEAD']);
    const remote = git(['ls-remote', 'https://github.com/raptoravis/yunxing.git', 'HEAD']);
    requireState(/^[a-f0-9]{40,64}$/.test(head) && /^[a-f0-9]{40,64}\s+HEAD$/.test(remote), 'Unavailable repository revision');
    return head === remote.split(/\s/)[0] ? 'current' : 'stale';
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
    try {
        const [op, ...args] = process.argv.slice(2);
        const input = () => JSON.parse(fs.readFileSync(0, 'utf8').replace(/^\uFEFF/, ''));
        let result;
        switch (op) {
            case 'marketplace': result = marketplace(input(), args[0]) ? 'current' : 'missing'; break;
            case 'claude-version': result = claudeVersion(input(), args[0]); break;
            case 'claude': result = claudeState(input(), ...args); break;
            case 'codex': result = codexState(input(), args[0]); break;
            case 'opencode': result = openCodeState(args[0]); break;
            case 'outdated': result = outdatedState(input(), Number(args[0])); break;
            case 'dsh-list': result = dshInventory(fs.readFileSync(0, 'utf8')); break;
            case 'grok': result = grokState(input()); break;
            default: throw new Error('Unknown state operation');
        }
        console.log(result);
    } catch (e) { console.error(`Plugin state unknown: ${e.message}`); process.exitCode = 2; }
}
