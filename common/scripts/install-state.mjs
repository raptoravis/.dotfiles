import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';

export function parseVersion(value) {
    const m = /^(?:v)?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$/.exec(value);
    if (!m || m[4]?.split('.').some(x => /^0\d+$/.test(x))) return null;
    return { core: m.slice(1, 4).map(BigInt), pre: m[4]?.split('.') || [] };
}
export function compareVersions(a, b) {
    const x = parseVersion(a), y = parseVersion(b);
    if (!x || !y) return null;
    for (let i = 0; i < 3; i++) if (x.core[i] !== y.core[i]) return x.core[i] < y.core[i] ? -1 : 1;
    if (!x.pre.length || !y.pre.length) return x.pre.length === y.pre.length ? 0 : x.pre.length ? -1 : 1;
    for (let i = 0; i < Math.max(x.pre.length, y.pre.length); i++) {
        const p = x.pre[i], q = y.pre[i];
        if (p === q) continue;
        if (p === undefined || q === undefined) return p === undefined ? -1 : 1;
        const pn = /^\d+$/.test(p), qn = /^\d+$/.test(q);
        if (pn && qn) return BigInt(p) < BigInt(q) ? -1 : 1;
        if (pn !== qn) return pn ? -1 : 1;
        return p < q ? -1 : 1;
    }
    return 0;
}
export function decideInstall(pkg, installed, latest) {
    if (!parseVersion(latest) || installed === 'unknown') return 'unknown';
    if (installed === 'missing') return 'install';
    const cmp = compareVersions(installed, latest);
    if (cmp === null) return 'unknown';
    if (cmp >= 0) return 'skip';
    const a = parseVersion(installed), b = parseVersion(latest);
    return ['@deepseek-ai/dsh', '@deepseek-harness-tui/dsh-tui'].includes(pkg) ||
        (!b.pre.length && a.core[0] === b.core[0] && (a.core[0] !== 0n || a.core[1] === b.core[1])) ? 'install' : 'skip';
}
export function installedState(root, pkg) {
    try {
        if (!path.isAbsolute(root)) return 'unknown';
        try { if (!fs.statSync(root).isDirectory()) return 'unknown'; }
        catch (e) {
            if (e.code !== 'ENOENT') return 'unknown';
            // Windows may report ENOENT below a file; verify the first existing ancestor.
            for (let candidate = root; ; candidate = path.dirname(candidate)) {
                try { return fs.statSync(candidate).isDirectory() ? 'missing' : 'unknown'; }
                catch (error) {
                    if (error.code !== 'ENOENT') return 'unknown';
                    try { fs.lstatSync(candidate); return 'unknown'; }
                    catch (entryError) { if (entryError.code !== 'ENOENT') return 'unknown'; }
                }
                if (path.dirname(candidate) === candidate) return 'unknown';
            }
        }
        const location = path.join(root, pkg);
        try { fs.lstatSync(location); } catch (e) { return e.code === 'ENOENT' ? 'missing' : 'unknown'; }
        const manifest = JSON.parse(fs.readFileSync(path.join(location, 'package.json'), 'utf8'));
        return manifest.name === pkg && parseVersion(manifest.version) ? manifest.version : 'unknown';
    } catch { return 'unknown'; }
}
function npm(args) {
    // npm.cmd needs cmd.exe on Windows; argv values are restricted package/version/known flags.
    const result = spawnSync(process.platform === 'win32' ? 'npm.cmd' : 'npm', args,
        { encoding: 'utf8', shell: process.platform === 'win32' });
    if (['install', 'uninstall'].includes(args[0])) {
        if (result.stdout) process.stdout.write(result.stdout);
        if (result.stderr) process.stderr.write(result.stderr);
    } else if (result.status !== 0 && result.stderr) process.stderr.write(result.stderr);
    if (result.error) console.error(result.error.message);
    return result;
}
export function run(mode, pkg, flags = [], command = npm) {
    if (!/^(?:@[a-z0-9._-]+\/)?[a-z0-9._-]+$/.test(pkg) || flags.some(x => !/^--[a-z-]+$/.test(x))) return 1;
    const rootResult = command(['root', '-g']);
    const root = rootResult.stdout?.trim();
    if (rootResult.status !== 0 || !root || !path.isAbsolute(root)) { console.error('Cannot inspect global npm root; preserving packages'); return 1; }
    const installed = installedState(root, pkg);
    if (installed === 'unknown') { console.error(`Unknown installed state at ${path.join(root, pkg)}; preserving package`); return 1; }
    if (mode === 'migrate') {
        if (installed === 'missing') return 0;
        return command(['uninstall', '-g', pkg]).status === 0 && installedState(root, pkg) === 'missing' ? 0 : 1;
    }
    if (mode === 'missing-only' && installed !== 'missing') return 0;
    const viewArgs = ['view', pkg, 'version'];
    let remote = command(viewArgs);
    // npm can fail while reading the response body after its request retries.
    if (remote.status !== 0 && /\b(?:ECONNRESET|ETIMEDOUT|EAI_AGAIN)\b/.test(remote.stderr ?? '')) {
        console.error(`Retrying npm version lookup for ${pkg} after a network error`);
        remote = command(viewArgs);
    }
    const latest = remote.stdout?.trim();
    const decision = remote.status === 0 ? decideInstall(pkg, installed, latest) : 'unknown';
    if (decision === 'unknown') { console.error(`Cannot determine target for ${pkg}; skipping`); return 1; }
    if (decision === 'skip') { console.log(`${pkg} ${installed}: preserving current version`); return 0; }
    return command(['install', '-g', `${pkg}@${latest}`, ...flags]).status === 0 ? 0 : 1;
}
if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
    if (process.argv[2] === 'less-than') {
        const comparison = compareVersions(process.argv[3], process.argv[4]);
        process.exitCode = comparison === null ? 2 : comparison < 0 ? 0 : 1;
    } else process.exitCode = run(process.argv[2], process.argv[3] || '', process.argv.slice(4));
}
