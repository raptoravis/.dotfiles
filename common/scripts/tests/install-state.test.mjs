import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { compareVersions, decideInstall, installedState, run } from '../install-state.mjs';

test('strict semver, prerelease ordering and existing safe upgrade policy', () => {
    for (const [a,b,want] of [['1.2.3','1.2.3',0],['2.0.0','1.2.3',1],['1.0.0-rc.2','1.0.0-rc.10',-1],['1.0.0-alpha','1.0.0',-1],['1.0.0-beta-a','1.0.0-beta-b',-1],['1.2','1.2.3',null],['1.0.0-01','1.0.0',null]]) assert.equal(compareVersions(a,b),want);
    assert.equal(decideInstall('@openai/codex','0.1.0','0.2.0'),'skip');
    assert.equal(decideInstall('@openai/codex','1.0.0','2.0.0'),'skip');
    assert.equal(decideInstall('@openai/codex','1.0.0','1.1.0-rc.1'),'skip');
    assert.equal(decideInstall('@deepseek-ai/dsh','1.0.0','2.0.0-rc.1'),'install');
});

test('shared less-than CLI remains available to desktop version guards', () => {
    const helper = path.resolve(import.meta.dirname, '../install-state.mjs');
    for (const [left, right, status] of [['1.0.0', '2.0.0', 0], ['2.0.0', '1.0.0', 1], ['1.0.0', '1.0.0', 1], ['invalid', '1.0.0', 2]]) {
        const result = spawnSync(process.execPath, [helper, 'less-than', left, right]);
        assert.equal(result.status, status);
    }
    assert.match(fs.readFileSync(path.resolve(import.meta.dirname, '../install-npm-cli.ps1'), 'utf8'), /function Test-SemverLt/);
    assert.match(fs.readFileSync(path.resolve(import.meta.dirname, '../install-npm-cli.sh'), 'utf8'), /semver_lt\(\)/);
});
test('npm command traces preserve unknown installs and perform zero mutations on repeated unchanged runs', t => {
    const temp=fs.mkdtempSync(path.join(os.tmpdir(),'npm-state-')); t.after(()=>fs.rmSync(temp,{recursive:true,force:true}));
    const pkg='@earendil-works/pi-coding-agent';
    for (const scenario of ['current','newer','prerelease-newer','partial','invalid','wrong-name','remote-failed','remote-invalid','root-failed','root-invalid','missing','upgrade','migration','migration-failed']) {
        const root=path.join(temp,scenario); fs.mkdirSync(root); const location=path.join(root,pkg); const trace=[];
        let version=scenario==='newer'?'2.0.0':scenario==='prerelease-newer'?'1.0.0-rc.10':'1.0.0';
        const write=()=>{fs.mkdirSync(location,{recursive:true});fs.writeFileSync(path.join(location,'package.json'),JSON.stringify({name:pkg,version}));};
        if(scenario!=='missing')write();
        if(scenario==='partial')fs.unlinkSync(path.join(location,'package.json'));
        if(scenario==='invalid')fs.writeFileSync(path.join(location,'package.json'),'{');
        if(scenario==='wrong-name')fs.writeFileSync(path.join(location,'package.json'),'{"name":"other","version":"1.0.0"}');
        const marker=path.join(root,'marker');fs.writeFileSync(marker,'keep');
        const latest=scenario==='upgrade'?'1.1.0':scenario==='prerelease-newer'?'1.0.0-rc.2':scenario==='remote-invalid'?'oops':'1.0.0';
        const command=args=>{
            trace.push(args);
            if(args[0]==='root')return {status:scenario==='root-failed'?1:0,stdout:scenario==='root-invalid'?'relative':root};
            if(args[0]==='view')return {status:scenario==='remote-failed'?1:0,stdout:latest};
            if(args[0]==='install'){assert.deepEqual(args.slice(0,2),['install','-g']);assert.equal(args[2],`${pkg}@${latest}`);assert.equal(args[3],'--ignore-scripts');version=latest;write();return {status:0};}
            if(args[0]==='uninstall'){if(scenario==='migration-failed')return {status:1};fs.rmSync(location,{recursive:true});return {status:0};}
            throw Error('unexpected command');
        };
        for(let i=0;i<2;i++)run(scenario.startsWith('migration')?'migrate':'install',pkg,['--ignore-scripts'],command);
        const mutations=trace.filter(x=>['install','uninstall'].includes(x[0]));
        assert.equal(mutations.length,['missing','upgrade','migration'].includes(scenario)?1:scenario==='migration-failed'?2:0,scenario);
        assert.equal(fs.readFileSync(marker,'utf8'),'keep');
        if(['partial','invalid','wrong-name'].includes(scenario))assert.equal(installedState(root,pkg),'unknown');
    }
});
test('all npm and native entry points delegate to shared guards', () => {
    const root=path.resolve(import.meta.dirname,'../../..');
    for(const platform of ['linux','mac']){
        const s=fs.readFileSync(path.join(root,`install-${platform}.sh`),'utf8');
        assert.match(s,/source "\$DOTFILES_DIR\/common\/scripts\/install-npm-cli.sh"/);
        assert.match(s,/install-omp-native.sh/);assert.doesNotMatch(s,/Repairing incomplete/);
        for(const helper of ['refresh_checkout','ensure_skill_link'])assert.match(s,new RegExp(helper));
    }
    const ps=fs.readFileSync(path.join(root,'install-windows.ps1'),'utf8');assert.match(ps,/install-npm-cli.ps1/);assert.match(ps,/Set-SkillLink/);assert.doesNotMatch(ps,/re-cloning/);
    const make=fs.readFileSync(path.join(root,'Makefile.toml'),'utf8');assert.match(make,/script = \["bash common\/scripts\/install-ai-clis.sh"\]/);
    for(const file of ['install-ai-clis.sh','install-ai-clis-windows.ps1']){
        const s=fs.readFileSync(path.join(root,'common/scripts',file),'utf8');
        for(const tool of ['npm-cli','claude-native','omp-native','grok-native'])assert.ok(s.includes(`install-${tool}`));
        assert.ok(s.includes('--ignore-scripts'));assert.match(s,/command -v agy|Get-Command agy/);
    }
});

test('missing-only policy validates state and avoids upgrading existing packages', t => {
    const root=fs.mkdtempSync(path.join(os.tmpdir(),'npm-missing-'));
    t.after(()=>fs.rmSync(root,{recursive:true,force:true}));
    const pkg='puppeteer', location=path.join(root,pkg);fs.mkdirSync(location);
    fs.writeFileSync(path.join(location,'package.json'),JSON.stringify({name:pkg,version:'1.0.0'}));
    const calls=[];
    const command=args=>{calls.push(args);if(args[0]==='root')return {status:0,stdout:root};throw Error('unexpected query or mutation');};
    assert.equal(run('missing-only',pkg,['--ignore-scripts'],command),0);
    assert.deepEqual(calls,[['root','-g']]);
    fs.writeFileSync(path.join(location,'package.json'),'{');
    assert.equal(run('missing-only',pkg,[],command),1);
});

test('npm version lookup retries a connection reset before installing', t => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'npm-retry-'));
    t.after(() => fs.rmSync(root, { recursive: true, force: true }));
    const calls = [];
    const results = [
        { status: 0, stdout: root },
        { status: 1, stderr: 'npm error code ECONNRESET' },
        { status: 0, stdout: '1.2.3' },
        { status: 0 },
    ];
    assert.equal(run('install', 'example', [], args => {
        calls.push(args);
        return results.shift();
    }), 0);
    assert.deepEqual(calls, [
        ['root', '-g'],
        ['view', 'example', 'version'],
        ['view', 'example', 'version'],
        ['install', '-g', 'example@1.2.3'],
    ]);
});

test('fresh npm global root allows first install and migration without uninstalling', t => {
    const temp=fs.mkdtempSync(path.join(os.tmpdir(),'npm-fresh-root-'));
    t.after(()=>fs.rmSync(temp,{recursive:true,force:true}));
    const root=path.join(temp,'not-created','node_modules'), calls=[];
    const command=args=>{calls.push(args);if(args[0]==='root')return {status:0,stdout:root};if(args[0]==='view')return {status:0,stdout:'1.2.3'};if(args[0]==='install')return {status:0};throw Error('unexpected destructive operation');};
    assert.equal(installedState(root,'example'),'missing');
    assert.equal(run('migrate','example',[],command),0);
    assert.deepEqual(calls,[['root','-g']]);calls.length=0;
    assert.equal(run('install','example',[],command),0);
    assert.deepEqual(calls,[['root','-g'],['view','example','version'],['install','-g','example@1.2.3']]);
    assert.equal(fs.existsSync(root),false);
    fs.writeFileSync(path.join(temp,'file'),'marker');
    assert.equal(installedState(path.join(temp,'file','nested'),'example'),'unknown');
    assert.equal(installedState('relative','example'),'unknown');
    t.mock.method(fs,'statSync',()=>{throw Object.assign(new Error('access denied'),{code:'EACCES'});});
    assert.equal(installedState(root,'example'),'unknown');
});
