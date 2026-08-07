'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const { packOpusPackets, pcm16ToWav } = require('../../kfptss/js/voiceprint-audio.js');


test('packOpusPackets prefixes every packet with a little-endian uint16 length', () => {
    const packed = packOpusPackets([
        Uint8Array.from([1, 2, 3]),
        Uint8Array.from([4, 5]),
    ]);

    assert.deepEqual(
        Array.from(packed),
        [3, 0, 1, 2, 3, 2, 0, 4, 5],
    );
});


test('pcm16ToWav writes a mono 16-bit RIFF header and PCM payload', () => {
    const wav = pcm16ToWav(Int16Array.from([0, 32767, -32768]), 16000);
    const view = new DataView(wav.buffer, wav.byteOffset, wav.byteLength);
    const ascii = (start, length) => String.fromCharCode(...wav.slice(start, start + length));

    assert.equal(ascii(0, 4), 'RIFF');
    assert.equal(ascii(8, 4), 'WAVE');
    assert.equal(ascii(36, 4), 'data');
    assert.equal(view.getUint16(22, true), 1);
    assert.equal(view.getUint32(24, true), 16000);
    assert.equal(view.getUint16(34, true), 16);
    assert.equal(view.getUint32(40, true), 6);
    assert.equal(wav.byteLength, 50);
});


test('notice messages update a dedicated text node without replacing the close button', () => {
    const root = path.resolve(__dirname, '../..');
    const template = fs.readFileSync(path.join(root, 'templates/online/voiceprint.html'), 'utf8');
    const controller = fs.readFileSync(path.join(root, 'kfptss/js/voiceprint-page.js'), 'utf8');

    assert.match(template, /id="noticeText"/);
    assert.match(controller, /byId\('noticeText'\)\.textContent = message/);
    assert.doesNotMatch(controller, /notice\.textContent = message/);
});


test('default voiceprint group id is generic and does not embed an app id', () => {
    const root = path.resolve(__dirname, '../..');
    const controller = fs.readFileSync(path.join(root, 'kfptss/js/voiceprint-page.js'), 'utf8');

    assert.match(controller, /DEFAULT_GROUP\s*=\s*\{\s*id:\s*'vp_demo'/);
});
