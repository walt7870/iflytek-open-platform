(function(root, factory) {
    'use strict';

    const api = factory(root);
    if (typeof module === 'object' && module.exports) {
        module.exports = api;
    }
    if (root) {
        root.VoiceprintAudio = api;
    }
})(typeof window !== 'undefined' ? window : null, function(root) {
    'use strict';

    const SAMPLE_RATE = 16000;
    const FRAME_SAMPLES = 320;
    const OPUS_BITRATE = 24000;

    function packOpusPackets(packets) {
        const totalBytes = packets.reduce(function(total, packet) {
            if (!(packet instanceof Uint8Array) || packet.byteLength === 0 || packet.byteLength > 65535) {
                throw new Error('Opus 数据包长度非法');
            }
            return total + 2 + packet.byteLength;
        }, 0);
        const output = new Uint8Array(totalBytes);
        const view = new DataView(output.buffer);
        let offset = 0;
        packets.forEach(function(packet) {
            view.setUint16(offset, packet.byteLength, true);
            offset += 2;
            output.set(packet, offset);
            offset += packet.byteLength;
        });
        return output;
    }

    function pcm16ToWav(pcm, sampleRate) {
        if (!(pcm instanceof Int16Array)) {
            throw new Error('WAV 输入必须是 Int16Array');
        }
        const wav = new Uint8Array(44 + pcm.byteLength);
        const view = new DataView(wav.buffer);
        const writeAscii = function(offset, value) {
            for (let i = 0; i < value.length; i += 1) {
                wav[offset + i] = value.charCodeAt(i);
            }
        };
        writeAscii(0, 'RIFF');
        view.setUint32(4, 36 + pcm.byteLength, true);
        writeAscii(8, 'WAVE');
        writeAscii(12, 'fmt ');
        view.setUint32(16, 16, true);
        view.setUint16(20, 1, true);
        view.setUint16(22, 1, true);
        view.setUint32(24, sampleRate, true);
        view.setUint32(28, sampleRate * 2, true);
        view.setUint16(32, 2, true);
        view.setUint16(34, 16, true);
        writeAscii(36, 'data');
        view.setUint32(40, pcm.byteLength, true);
        wav.set(new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength), 44);
        return wav;
    }

    function floatToPcm16(floatSamples) {
        const pcm = new Int16Array(floatSamples.length);
        for (let i = 0; i < floatSamples.length; i += 1) {
            const sample = Math.max(-1, Math.min(1, floatSamples[i]));
            pcm[i] = sample < 0 ? Math.round(sample * 32768) : Math.round(sample * 32767);
        }
        return pcm;
    }

    function requireBrowserAudio() {
        if (!root || !root.AudioContext || !root.OfflineAudioContext) {
            throw new Error('当前浏览器不支持 Web Audio API');
        }
        if (!root.AudioEncoder || !root.AudioData) {
            throw new Error('当前浏览器不支持 WebCodecs Opus，请使用最新版 Chrome 或 Edge');
        }
    }

    async function decodeBlob(blob) {
        requireBrowserAudio();
        const context = new root.AudioContext();
        try {
            return await context.decodeAudioData(await blob.arrayBuffer());
        } catch (error) {
            throw new Error('浏览器无法解码该音频文件，请改用 WAV、MP3、M4A 或 WebM: ' + error.message);
        } finally {
            await context.close();
        }
    }

    async function normalizeToPcm(audioBuffer) {
        const targetFrames = Math.max(1, Math.ceil(audioBuffer.duration * SAMPLE_RATE));
        const offline = new root.OfflineAudioContext(1, targetFrames, SAMPLE_RATE);
        const source = offline.createBufferSource();
        source.buffer = audioBuffer;
        source.connect(offline.destination);
        source.start(0);
        const rendered = await offline.startRendering();
        return floatToPcm16(rendered.getChannelData(0));
    }

    async function encodeOpus(pcm) {
        requireBrowserAudio();
        const config = {
            codec: 'opus',
            sampleRate: SAMPLE_RATE,
            numberOfChannels: 1,
            bitrate: OPUS_BITRATE,
        };
        const support = await root.AudioEncoder.isConfigSupported(config);
        if (!support.supported) {
            throw new Error('当前浏览器的 WebCodecs 不支持 16 kHz 单声道 Opus');
        }

        const packets = [];
        let encoderError = null;
        const encoder = new root.AudioEncoder({
            output: function(chunk) {
                const packet = new Uint8Array(chunk.byteLength);
                chunk.copyTo(packet);
                packets.push(packet);
            },
            error: function(error) {
                encoderError = error;
            },
        });
        encoder.configure(config);

        for (let offset = 0; offset < pcm.length; offset += FRAME_SAMPLES) {
            const frame = new Int16Array(FRAME_SAMPLES);
            frame.set(pcm.subarray(offset, Math.min(offset + FRAME_SAMPLES, pcm.length)));
            const audioData = new root.AudioData({
                format: 's16',
                sampleRate: SAMPLE_RATE,
                numberOfFrames: FRAME_SAMPLES,
                numberOfChannels: 1,
                timestamp: Math.round(offset * 1000000 / SAMPLE_RATE),
                data: frame,
            });
            encoder.encode(audioData);
            audioData.close();
        }
        await encoder.flush();
        encoder.close();
        if (encoderError) {
            throw new Error('Opus 编码失败: ' + encoderError.message);
        }
        if (!packets.length) {
            throw new Error('Opus 编码没有产生音频帧');
        }
        return { bytes: packOpusPackets(packets), frameCount: packets.length };
    }

    async function prepareAudio(blob) {
        const started = performance.now();
        const decoded = await decodeBlob(blob);
        const pcm = await normalizeToPcm(decoded);
        const wavBytes = pcm16ToWav(pcm, SAMPLE_RATE);
        const encodeStarted = performance.now();
        const encoded = await encodeOpus(pcm);
        const encodeMs = performance.now() - encodeStarted;
        return {
            wavBlob: new Blob([wavBytes], { type: 'audio/wav' }),
            opusBlob: new Blob([encoded.bytes], { type: 'application/octet-stream' }),
            metrics: {
                input_bytes: blob.size,
                source_bytes: wavBytes.byteLength,
                opus_bytes: encoded.bytes.byteLength,
                duration_ms: Math.round(pcm.length * 1000 / SAMPLE_RATE),
                encode_ms: Math.round(encodeMs * 100) / 100,
                prepare_ms: Math.round((performance.now() - started) * 100) / 100,
                frame_count: encoded.frameCount,
            },
        };
    }

    async function startRecording() {
        if (!root || !root.navigator || !root.navigator.mediaDevices) {
            throw new Error('当前页面无法使用麦克风，请通过 HTTPS 或 localhost 打开');
        }
        const stream = await root.navigator.mediaDevices.getUserMedia({
            audio: {
                channelCount: 1,
                echoCancellation: true,
                noiseSuppression: true,
                autoGainControl: true,
            },
        });
        const preferred = 'audio/webm;codecs=opus';
        const options = root.MediaRecorder.isTypeSupported(preferred) ? { mimeType: preferred } : {};
        const recorder = new root.MediaRecorder(stream, options);
        const chunks = [];
        recorder.addEventListener('dataavailable', function(event) {
            if (event.data && event.data.size) chunks.push(event.data);
        });
        recorder.start(250);

        return {
            startedAt: Date.now(),
            stop: function() {
                return new Promise(function(resolve, reject) {
                    recorder.addEventListener('error', function(event) {
                        stream.getTracks().forEach(function(track) { track.stop(); });
                        reject(event.error || new Error('录音失败'));
                    }, { once: true });
                    recorder.addEventListener('stop', function() {
                        stream.getTracks().forEach(function(track) { track.stop(); });
                        resolve(new Blob(chunks, { type: recorder.mimeType || 'audio/webm' }));
                    }, { once: true });
                    recorder.stop();
                });
            },
            cancel: function() {
                stream.getTracks().forEach(function(track) { track.stop(); });
                if (recorder.state !== 'inactive') recorder.stop();
            },
        };
    }

    function supportStatus() {
        return {
            webAudio: Boolean(root && root.AudioContext && root.OfflineAudioContext),
            webCodecsOpus: Boolean(root && root.AudioEncoder && root.AudioData),
            microphone: Boolean(root && root.navigator && root.navigator.mediaDevices),
        };
    }

    return {
        SAMPLE_RATE,
        FRAME_SAMPLES,
        OPUS_BITRATE,
        packOpusPackets,
        pcm16ToWav,
        prepareAudio,
        startRecording,
        supportStatus,
    };
});
