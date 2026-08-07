'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const {
    readStoredAuth,
    resolveAuth,
    writeStoredAuth,
} = require('../../kfptss/js/voice-clone-auth.js');

const root = path.resolve(__dirname, '../..');
const templatePath = path.join(root, 'templates/online/voice_clone.html');
const backendPath = path.join(root, 'server/online/voice_clone.py');

function createStorage(initial = {}) {
    const values = new Map(Object.entries(initial));
    return {
        getItem(key) {
            return values.has(key) ? values.get(key) : null;
        },
        setItem(key, value) {
            values.set(key, value);
        },
        snapshot() {
            return Object.fromEntries(values);
        },
    };
}

test('resolveAuth chooses stored, parent, then default values per field and trims them', () => {
    assert.deepEqual(resolveAuth(
        { appid: ' stored-app ', apikey: '', apisecret: '' },
        { appid: 'parent-app', apikey: ' parent-key ', apisecret: '' },
        { appid: 'default-app', apikey: 'default-key', apisecret: ' default-secret ' },
    ), {
        appid: 'stored-app',
        apikey: 'parent-key',
        apisecret: 'default-secret',
    });
});

test('readStoredAuth and writeStoredAuth use voice clone localStorage keys', () => {
    const storage = createStorage({
        vc_appid: 'old-app',
        vc_apikey: 'old-key',
        vc_apisecret: 'old-secret',
    });

    assert.deepEqual(readStoredAuth(storage), {
        appid: 'old-app',
        apikey: 'old-key',
        apisecret: 'old-secret',
    });

    writeStoredAuth(storage, {
        appid: ' new-app ',
        apikey: ' new-key ',
        apisecret: ' new-secret ',
    });

    assert.deepEqual(storage.snapshot(), {
        vc_appid: 'new-app',
        vc_apikey: 'new-key',
        vc_apisecret: 'new-secret',
    });
});

test('voice clone page exposes the three authorization inputs and visibility control', () => {
    const template = fs.readFileSync(templatePath, 'utf8');

    assert.match(template, /id="vc-appid"/);
    assert.match(template, /id="vc-apikey"[^>]*type="password"/);
    assert.match(template, /id="vc-apisecret"[^>]*type="password"/);
    assert.match(template, /id="btn-toggle-auth-visibility"/);
    assert.match(template, /voice-clone-auth\.js/);
});

test('voice clone page initializes, reads, and persists auth through visible inputs', () => {
    const template = fs.readFileSync(templatePath, 'utf8');

    assert.match(template, /VoiceCloneAuth\.resolveAuth/);
    assert.match(template, /VoiceCloneAuth\.readStoredAuth\(window\.localStorage\)/);
    assert.match(template, /VoiceCloneAuth\.writeStoredAuth\(window\.localStorage, getAuth\(\)\)/);
    assert.match(template, /appid:\s*\$\('#vc-appid'\)\.val\(\)/);
    assert.match(template, /apikey:\s*\$\('#vc-apikey'\)\.val\(\)/);
    assert.match(template, /apisecret:\s*\$\('#vc-apisecret'\)\.val\(\)/);
});

test('training and synthesis validate every credential they require before AJAX', () => {
    const template = fs.readFileSync(templatePath, 'utf8');

    assert.match(template, /if\s*\(!auth\.appid\)\s*\{[^}]*请配置 APPID[^}]*return;/s);
    assert.match(template, /if\s*\(!auth\.apikey\)\s*\{[^}]*请配置 API Key[^}]*return;/s);
    assert.match(template, /if\s*\(!auth\.apisecret\)\s*\{[^}]*请配置 API Secret[^}]*return;/s);
});

test('voice clone content height does not grow with its embedding iframe viewport', () => {
    const template = fs.readFileSync(templatePath, 'utf8');
    const contentRowRule = template.match(/\.content-row\s*\{([^}]*)\}/s);

    assert.ok(contentRowRule, 'content-row CSS rule should exist');
    assert.doesNotMatch(contentRowRule[1], /100vh/);
    assert.match(contentRowRule[1], /min-height:\s*560px/);
});

test('voice clone backend never falls back to literal credentials', () => {
    const backend = fs.readFileSync(backendPath, 'utf8');

    assert.doesNotMatch(backend, /os\.environ\.get\('TTS_APPID'\)\s+or\s+['"][^'"]+['"]/);
    assert.doesNotMatch(backend, /os\.environ\.get\('TTS_KEY'\)\s+or\s+['"][^'"]+['"]/);
    assert.doesNotMatch(backend, /os\.environ\.get\('TTS_SECRET'\)\s+or\s+['"][^'"]+['"]/);
});
