import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { claudeVersion, claudeState, codexState, marketplace, openCodeState, outdatedState,
    grokState, dshInventory } from '../plugin-install-state.mjs';

test('Claude manifests, scopes and disabled state fail closed', t => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'plugin-state-'));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    fs.mkdirSync(path.join(root, '.claude-plugin'));
    fs.writeFileSync(path.join(root, '.claude-plugin/marketplace.json'), JSON.stringify({ plugins: [{ name: 'yunxing', source: './' }] }));
    fs.writeFileSync(path.join(root, '.claude-plugin/plugin.json'), JSON.stringify({ name: 'yunxing', version: '2' }));
    assert.equal(claudeVersion([{ name: 'yunxing', installLocation: root }], 'yunxing'), '2');
    for (const enabled of [true, false]) {
        const row = { id: 'yunxing@yunxing', scope: 'user', version: '2', enabled };
        assert.equal(claudeState([row], 'yunxing', '2'), 'current');
        assert.equal(claudeState([row], 'yunxing', '3'), 'stale');
    }
    for (const name of ['yunxing', 'claude-hud']) {
        for (const scope of ['project', 'local']) {
            const nonUser = { id: `${name}@${name}`, scope, version: '2' };
            assert.throws(() => claudeState([nonUser], name, '2'), /preserving scope/);
            assert.equal(claudeState([nonUser, { ...nonUser, scope: 'user', version: '1' }], name, '2'), 'stale');
        }
    }
    for (const value of [null, {}, [null], [{}]]) {
        assert.throws(() => marketplace(value, 'yunxing'));
        assert.throws(() => claudeState(value, 'yunxing', '2'));
    }
    assert.throws(() => claudeState([{ id: 'yunxing@yunxing', scope: 'user' }], 'yunxing', '2'));
    fs.writeFileSync(path.join(root, '.claude-plugin/plugin.json'), '{}');
    assert.throws(() => claudeVersion([{ name: 'yunxing', installLocation: root }], 'yunxing'));
});
test('Codex validates successful full inventories and manifest versions', t => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'codex-state-'));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    const manifest = path.join(root, 'plugin.json');
    fs.writeFileSync(manifest, '{"name":"yunxing","version":"2"}');
    assert.equal(codexState({ installed: [] }, manifest), 'missing');
    for (const version of ['1', '2']) assert.equal(codexState({ installed: [{ name: 'yunxing', marketplaceName: 'yunxing', version }] }, manifest), version === '2' ? 'current' : 'stale');
    const disabled = { name: 'yunxing', marketplaceName: 'yunxing', enabled: false, version: '2' };
    assert.equal(codexState({ installed: [disabled] }, manifest), 'current');
    assert.throws(() => codexState({ installed: [{ ...disabled, version: '1' }] }, manifest),
        /would enable the disabled plugin/);
    for (const data of [{}, { installed: null }, { installed: [{}] }, []]) assert.throws(() => codexState(data, manifest));
});
test('OpenCode retains main spec and cleans legacy entries only on valid configs', t => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'oc-state-'));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    const file = path.join(root, 'config.json');
    assert.equal(openCodeState(file), 'missing');
    const target = 'github:raptoravis/yunxing#main';
    fs.writeFileSync(file, JSON.stringify({ plugin: ['legacy'], plugins: ['other', 'yunxing@1', target] }));
    assert.equal(openCodeState(file), 'current');
    assert.deepEqual(JSON.parse(fs.readFileSync(file)), { plugins: ['other', target] });
    const before = fs.readFileSync(file, 'utf8');
    assert.equal(openCodeState(file), 'current');
    assert.equal(fs.readFileSync(file, 'utf8'), before);
    for (const value of ['bad JSON', '[]', 'null', '{"plugins":{}}']) {
        fs.writeFileSync(file, value); assert.throws(() => openCodeState(file));
        assert.equal(fs.readFileSync(file, 'utf8'), value);
    }
});
test('DSH accepts documented outdated exits only with valid object output', () => {
    for (const status of [0, 1]) assert.equal(outdatedState({}, status), '');
    assert.equal(outdatedState({ yunxing: { current: '1', latest: '2' } }, 1), 'yunxing');
    for (const value of [null, [], 'x', { yunxing: {} }]) assert.throws(() => outdatedState(value, 1));
    assert.throws(() => outdatedState({}, 2));
    assert.equal(dshInventory('[{"name":"profile","path":"/profile"}]'), '');
    assert.equal(dshInventory('[{"name":"profile","path":"/profile","dependencies":{"yunxing":{"version":"2"}}}]'), 'yunxing@2');
    for (const value of ['', 'warning: unavailable', '{}']) assert.throws(() => dshInventory(value));
    for (const dependencies of [null, [], 'invalid', 0, false]) {
        assert.throws(() => dshInventory(JSON.stringify([{ name: 'profile', path: '/profile', dependencies }])), /Invalid DSH dependencies/);
    }
});
test('Grok compares exact revisions and preserves unknown repositories', () => {
    const row = { status: 'installed', name: 'yunxing', repo_key: 'yunxing-b352da30', version: '2.1.0',
        path: 'C:\\Users\\rapto\\.grok\\installed-plugins\\yunxing-b352da30',
        source: 'https://github.com/raptoravis/yunxing', marketplace: null };
    const head = 'a'.repeat(40), newer = 'b'.repeat(40);
    assert.equal(grokState([row], args => args[0] === '-C' ? head : `${head}\tHEAD`), 'current');
    assert.equal(grokState([row], args => args[0] === '-C' ? head : `${newer}\tHEAD`), 'stale');
    assert.equal(grokState([{ ...row, source: row.source + '.git' }],
        args => args[0] === '-C' ? head : `${head}\tHEAD`), 'current');
    assert.equal(grokState([], () => { throw new Error('No git query expected'); }), 'missing');
    for (const invalid of [{ source: row.source + '/other' }, { source: 'https://github.com/other/yunxing' },
        { name: 'other' }, { status: 'error' }]) {
        assert.throws(() => grokState([{ ...row, ...invalid }], () => { throw new Error('Unexpected git query'); }), /Unknown Grok source/);
    }
    assert.throws(() => grokState([row], () => { throw new Error('remote unavailable'); }));
    assert.throws(() => grokState([row], () => 'bad revision'));
    assert.throws(() => grokState({}));
});
