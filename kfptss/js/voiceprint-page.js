(function(window, document) {
    'use strict';

    const GROUP_STORAGE_KEY = 'XF_VOICEPRINT_GROUP_V2';
    const DEFAULT_GROUP = { id: 'vp_demo', name: '声纹带宽测试库' };
    const state = {
        features: [],
        editingFeatureId: '',
        logs: [],
        lameUrl: '',
    };

    function byId(id) {
        return document.getElementById(id);
    }

    function escapeHtml(value) {
        return String(value == null ? '' : value).replace(/[&<>'"]/g, function(char) {
            return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' })[char];
        });
    }

    function formatBytes(value) {
        const bytes = Number(value || 0);
        if (!Number.isFinite(bytes) || bytes <= 0) return '-';
        if (bytes < 1024) return bytes + ' B';
        if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
        return (bytes / 1024 / 1024).toFixed(2) + ' MB';
    }

    function formatMs(value) {
        const ms = Number(value);
        return Number.isFinite(ms) ? ms.toFixed(ms >= 100 ? 0 : 2) + ' ms' : '-';
    }

    function ratio(value, baseline) {
        const number = Number(value);
        const total = Number(baseline);
        return number > 0 && total > 0 ? (number / total * 100).toFixed(1) + '%' : '-';
    }

    function log(message, level) {
        const now = new Date();
        const timestamp = now.toLocaleTimeString('zh-CN', { hour12: false }) + '.' + String(now.getMilliseconds()).padStart(3, '0');
        state.logs.unshift({ timestamp, message: String(message), level: level || 'info' });
        state.logs = state.logs.slice(0, 120);
        renderLogs();
    }

    function renderLogs() {
        const output = byId('logOutput');
        if (!state.logs.length) {
            output.textContent = '暂无运行日志';
            output.classList.add('is-empty');
            return;
        }
        output.classList.remove('is-empty');
        output.textContent = state.logs.map(function(item) {
            return item.timestamp + '  [' + item.level.toUpperCase() + ']  ' + item.message;
        }).join('\n');
    }

    function showNotice(message, type) {
        const notice = byId('globalNotice');
        notice.className = 'notice notice-' + (type || 'info');
        byId('noticeText').textContent = message;
        notice.hidden = false;
    }

    function clearNotice() {
        byId('globalNotice').hidden = true;
    }

    async function apiFetch(url, options) {
        const response = await fetch(url, options || {});
        let payload = {};
        try {
            payload = await response.json();
        } catch (error) {
            payload = {};
        }
        if (!response.ok) {
            const exception = new Error(payload.error || payload.message || ('HTTP ' + response.status));
            exception.payload = payload;
            exception.status = response.status;
            throw exception;
        }
        return payload;
    }

    function groupId() {
        return byId('groupId').value.trim();
    }

    function groupBaseUrl() {
        return '/kfpt/api/voiceprint/groups/' + encodeURIComponent(groupId());
    }

    function saveGroupSettings() {
        const record = { id: groupId(), name: byId('groupName').value.trim() };
        localStorage.setItem(GROUP_STORAGE_KEY, JSON.stringify(record));
    }

    function loadGroupSettings() {
        let record = DEFAULT_GROUP;
        try {
            const stored = JSON.parse(localStorage.getItem(GROUP_STORAGE_KEY) || 'null');
            if (stored && stored.id) record = stored;
        } catch (error) {
            record = DEFAULT_GROUP;
        }
        byId('groupId').value = record.id;
        byId('groupName').value = record.name || DEFAULT_GROUP.name;
    }

    function setGroupStatus(status, text) {
        const indicator = byId('groupState');
        indicator.className = 'group-state state-' + status;
        indicator.querySelector('span:last-child').textContent = text;
    }

    function setButtonBusy(button, busy, busyText) {
        if (busy) {
            button.dataset.originalHtml = button.innerHTML;
            button.innerHTML = '<i class="fas fa-circle-notch fa-spin" aria-hidden="true"></i><span>' + escapeHtml(busyText) + '</span>';
            button.disabled = true;
        } else {
            button.innerHTML = button.dataset.originalHtml || button.innerHTML;
            button.disabled = false;
        }
    }

    class AudioSlot {
        constructor(prefix) {
            this.prefix = prefix;
            this.recording = null;
            this.prepared = null;
            this.timer = null;
            this.wavUrl = '';
            this.opusUrl = '';
            this.bind();
        }

        element(suffix) {
            return byId(this.prefix + suffix);
        }

        bind() {
            this.element('RecordBtn').addEventListener('click', () => this.toggleRecording());
            this.element('File').addEventListener('change', (event) => {
                const file = event.target.files[0];
                if (file) this.prepare(file, file.name);
            });
            this.element('ClearBtn').addEventListener('click', () => this.clear());
        }

        async toggleRecording() {
            const button = this.element('RecordBtn');
            if (this.recording) {
                const session = this.recording;
                this.recording = null;
                clearInterval(this.timer);
                button.classList.remove('is-recording');
                button.innerHTML = '<i class="fas fa-microphone" aria-hidden="true"></i><span>开始录音</span>';
                this.element('File').disabled = false;
                try {
                    const blob = await session.stop();
                    await this.prepare(blob, '麦克风录音.webm');
                } catch (error) {
                    this.setStatus(error.message, 'error');
                    log(error.message, 'error');
                }
                return;
            }

            try {
                this.clear();
                this.recording = await window.VoiceprintAudio.startRecording();
                button.classList.add('is-recording');
                button.innerHTML = '<i class="fas fa-stop" aria-hidden="true"></i><span>停止录音</span>';
                this.element('File').disabled = true;
                this.setStatus('正在录音', 'recording');
                this.updateTimer(this.recording.startedAt);
                this.timer = setInterval(() => this.updateTimer(this.recording.startedAt), 200);
                log(this.prefix === 'register' ? '开始采集注册音频' : '开始采集测试音频');
            } catch (error) {
                this.setStatus(error.message, 'error');
                log(error.message, 'error');
            }
        }

        updateTimer(startedAt) {
            const elapsed = Math.max(0, Date.now() - startedAt);
            this.element('Timer').textContent = (elapsed / 1000).toFixed(1) + ' s';
        }

        async prepare(blob, name) {
            this.setStatus('正在生成 16 kHz PCM 与 MSC Opus-WB', 'processing');
            this.element('ClearBtn').disabled = true;
            try {
                const prepared = await window.VoiceprintAudio.prepareAudio(blob);
                if (prepared.metrics.duration_ms < 500) {
                    throw new Error('有效音频需至少 0.5 秒，建议录制 3-5 秒清晰语音');
                }
                this.releaseUrls();
                this.prepared = prepared;
                this.wavUrl = URL.createObjectURL(prepared.wavBlob);
                this.opusUrl = URL.createObjectURL(prepared.opusBlob);
                const preview = this.element('Preview');
                preview.src = this.wavUrl;
                preview.hidden = false;
                this.element('DownloadWav').href = this.wavUrl;
                this.element('DownloadWav').download = this.baseName(name) + '.wav';
                this.element('DownloadOpus').href = this.opusUrl;
                this.element('DownloadOpus').download = this.baseName(name) + '.opus-wb';
                this.element('Downloads').hidden = false;
                this.element('Summary').innerHTML = [
                    '<strong>' + escapeHtml(name) + '</strong>',
                    '<span>' + (prepared.metrics.duration_ms / 1000).toFixed(1) + ' 秒</span>',
                    '<span>Opus ' + formatBytes(prepared.metrics.opus_bytes) + '</span>',
                    '<span>节省 ' + (100 - prepared.metrics.opus_bytes / prepared.metrics.source_bytes * 100).toFixed(1) + '%</span>',
                ].join('');
                this.setStatus('音频已就绪', 'ready');
                log('生成 ' + prepared.metrics.frame_count + ' 个 Opus 帧，上传体积 ' + formatBytes(prepared.metrics.opus_bytes));
            } catch (error) {
                this.prepared = null;
                this.setStatus(error.message, 'error');
                log(error.message, 'error');
            } finally {
                this.element('ClearBtn').disabled = false;
            }
        }

        baseName(name) {
            return String(name || 'voiceprint').replace(/\.[^.]+$/, '').replace(/[^A-Za-z0-9_-]+/g, '_') || 'voiceprint';
        }

        setStatus(message, stateName) {
            const status = this.element('Status');
            status.className = 'audio-status status-' + stateName;
            status.textContent = message;
        }

        appendTo(formData) {
            if (!this.prepared) throw new Error('请先录音或选择音频文件');
            formData.append('audio', this.prepared.opusBlob, 'voiceprint.opus-wb');
            formData.append('client_metrics', JSON.stringify(this.prepared.metrics));
        }

        releaseUrls() {
            if (this.wavUrl) URL.revokeObjectURL(this.wavUrl);
            if (this.opusUrl) URL.revokeObjectURL(this.opusUrl);
            this.wavUrl = '';
            this.opusUrl = '';
        }

        clear() {
            if (this.recording) {
                this.recording.cancel();
                this.recording = null;
            }
            clearInterval(this.timer);
            this.releaseUrls();
            this.prepared = null;
            this.element('File').value = '';
            this.element('File').disabled = false;
            this.element('Preview').removeAttribute('src');
            this.element('Preview').hidden = true;
            this.element('Downloads').hidden = true;
            this.element('Summary').innerHTML = '<span>尚未选择音频</span>';
            this.element('Timer').textContent = '0.0 s';
            this.element('RecordBtn').classList.remove('is-recording');
            this.element('RecordBtn').innerHTML = '<i class="fas fa-microphone" aria-hidden="true"></i><span>开始录音</span>';
            this.setStatus('等待音频', 'idle');
        }
    }

    let registerAudio;
    let recognizeAudio;

    async function createGroup() {
        clearNotice();
        saveGroupSettings();
        const button = byId('createGroupBtn');
        setButtonBusy(button, true, '创建中');
        try {
            const payload = await apiFetch('/kfpt/api/voiceprint/groups', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    group_id: groupId(),
                    group_name: byId('groupName').value.trim(),
                    group_info: '浏览器 Opus 带宽与声纹识别全流程测试',
                }),
            });
            setGroupStatus('ready', '声纹库已连接');
            showNotice('声纹库创建成功', 'success');
            log('创建声纹库 ' + payload.group_id + '，SID ' + (payload.sid || '-'));
            await refreshFeatures();
        } catch (error) {
            setGroupStatus('error', '声纹库不可用');
            showNotice(error.message, 'danger');
            log(error.message, 'error');
        } finally {
            setButtonBusy(button, false);
        }
    }

    async function refreshFeatures(options) {
        const silent = options && options.silent;
        saveGroupSettings();
        const button = byId('refreshGroupBtn');
        button.disabled = true;
        try {
            const payload = await apiFetch(groupBaseUrl() + '/features');
            state.features = payload.features || [];
            setGroupStatus('ready', '声纹库已连接');
            renderFeatures();
            syncFeatureStore();
            if (!silent) showNotice('人员声纹列表已刷新', 'success');
            log('查询到 ' + state.features.length + ' 条人员声纹，SID ' + (payload.sid || '-'));
        } catch (error) {
            state.features = [];
            renderFeatures();
            setGroupStatus('error', '请先创建声纹库');
            if (!silent) showNotice(error.message, 'danger');
            log(error.message, silent ? 'warn' : 'error');
        } finally {
            button.disabled = false;
        }
    }

    async function deleteGroup() {
        if (!window.confirm('确认删除当前声纹库及其中的全部人员声纹？此操作无法撤销。')) return;
        const button = byId('deleteGroupBtn');
        button.disabled = true;
        try {
            const payload = await apiFetch(groupBaseUrl(), { method: 'DELETE' });
            state.features = [];
            renderFeatures();
            syncFeatureStore();
            setGroupStatus('idle', '声纹库未创建');
            showNotice('声纹库已删除', 'success');
            log('删除声纹库 ' + payload.group_id + '，SID ' + (payload.sid || '-'), 'warn');
        } catch (error) {
            showNotice(error.message, 'danger');
            log(error.message, 'error');
        } finally {
            button.disabled = false;
        }
    }

    function syncFeatureStore() {
        if (!window.XfVoiceprintStore) return;
        window.XfVoiceprintStore.saveAll(state.features.map(function(feature) {
            return {
                featureId: feature.feature_id,
                name: feature.feature_info || feature.feature_id,
                uid: groupId(),
            };
        }));
    }

    function renderFeatures() {
        const rows = byId('featureRows');
        const empty = byId('featureEmpty');
        const count = byId('featureCount');
        count.textContent = state.features.length;
        empty.hidden = state.features.length > 0;
        rows.innerHTML = state.features.map(function(feature) {
            return '<tr>' +
                '<td><strong>' + escapeHtml(feature.feature_info || '未命名人员') + '</strong></td>' +
                '<td><code>' + escapeHtml(feature.feature_id) + '</code></td>' +
                '<td class="actions-cell">' +
                    '<button class="btn btn-sm btn-outline-primary" data-feature-action="test" data-feature-id="' + escapeHtml(feature.feature_id) + '"><i class="fas fa-wave-square" aria-hidden="true"></i><span>测试</span></button>' +
                    '<button class="btn btn-sm btn-outline-secondary" data-feature-action="update" data-feature-id="' + escapeHtml(feature.feature_id) + '"><i class="fas fa-sync-alt" aria-hidden="true"></i><span>更新</span></button>' +
                    '<button class="btn btn-sm btn-outline-danger" data-feature-action="delete" data-feature-id="' + escapeHtml(feature.feature_id) + '"><i class="fas fa-trash-alt" aria-hidden="true"></i><span>删除</span></button>' +
                '</td></tr>';
        }).join('');
        renderFeatureOptions();
    }

    function renderFeatureOptions() {
        const select = byId('verifyFeature');
        const previous = select.value;
        select.innerHTML = '<option value="">选择已注册人员</option>' + state.features.map(function(feature) {
            return '<option value="' + escapeHtml(feature.feature_id) + '">' + escapeHtml(feature.feature_info || feature.feature_id) + ' · ' + escapeHtml(feature.feature_id) + '</option>';
        }).join('');
        if (state.features.some(function(feature) { return feature.feature_id === previous; })) select.value = previous;
    }

    async function submitFeature(event) {
        event.preventDefault();
        clearNotice();
        const button = byId('featureSubmitBtn');
        const featureId = byId('featureId').value.trim();
        const formData = new FormData();
        formData.append('feature_id', featureId);
        formData.append('feature_info', byId('featureInfo').value.trim());
        registerAudio.appendTo(formData);
        const isUpdate = Boolean(state.editingFeatureId);
        const url = isUpdate
            ? groupBaseUrl() + '/features/' + encodeURIComponent(state.editingFeatureId)
            : groupBaseUrl() + '/features';
        setButtonBusy(button, true, isUpdate ? '更新中' : '注册中');
        const started = performance.now();
        try {
            const payload = await apiFetch(url, { method: isUpdate ? 'PUT' : 'POST', body: formData });
            payload.metrics.client.round_trip_ms = Math.round((performance.now() - started) * 100) / 100;
            updateDiagnostics(payload.metrics, registerAudio.prepared, payload.artifacts);
            showNotice(isUpdate ? '人员声纹更新成功' : '人员声纹注册成功', 'success');
            log((isUpdate ? '更新' : '注册') + '人员声纹 ' + payload.feature_id + '，SID ' + (payload.sid || '-'));
            resetFeatureForm();
            await refreshFeatures({ silent: true });
        } catch (error) {
            showNotice(error.message, 'danger');
            log(error.message, 'error');
        } finally {
            setButtonBusy(button, false);
        }
    }

    function resetFeatureForm() {
        state.editingFeatureId = '';
        byId('featureForm').reset();
        byId('featureId').disabled = false;
        byId('featureSubmitBtn').innerHTML = '<i class="fas fa-fingerprint" aria-hidden="true"></i><span>注册声纹</span>';
        byId('featureCancelBtn').hidden = true;
        byId('featureFormMode').textContent = '新人员';
        registerAudio.clear();
    }

    async function handleFeatureAction(event) {
        const button = event.target.closest('button[data-feature-action]');
        if (!button) return;
        const featureId = button.dataset.featureId;
        const feature = state.features.find(function(item) { return item.feature_id === featureId; });
        if (!feature) return;

        if (button.dataset.featureAction === 'test') {
            byId('verifyFeature').value = featureId;
            byId('modeVerify').checked = true;
            updateRecognitionMode();
            bootstrap.Tab.getOrCreateInstance(byId('recognition-tab')).show();
            byId('recognitionWorkspace').scrollIntoView({ behavior: 'smooth', block: 'start' });
            return;
        }
        if (button.dataset.featureAction === 'update') {
            state.editingFeatureId = featureId;
            byId('featureId').value = featureId;
            byId('featureId').disabled = true;
            byId('featureInfo').value = feature.feature_info || '';
            byId('featureFormMode').textContent = '更新人员';
            byId('featureSubmitBtn').innerHTML = '<i class="fas fa-sync-alt" aria-hidden="true"></i><span>更新声纹</span>';
            byId('featureCancelBtn').hidden = false;
            byId('featureForm').scrollIntoView({ behavior: 'smooth', block: 'center' });
            return;
        }

        if (!window.confirm('确认删除“' + (feature.feature_info || featureId) + '”的声纹？')) return;
        button.disabled = true;
        try {
            const payload = await apiFetch(groupBaseUrl() + '/features/' + encodeURIComponent(featureId), { method: 'DELETE' });
            showNotice('人员声纹已删除', 'success');
            log('删除人员声纹 ' + featureId + '，SID ' + (payload.sid || '-'), 'warn');
            await refreshFeatures({ silent: true });
        } catch (error) {
            showNotice(error.message, 'danger');
            log(error.message, 'error');
            button.disabled = false;
        }
    }

    function updateRecognitionMode() {
        const verify = byId('modeVerify').checked;
        byId('verifyTargetWrap').hidden = !verify;
        byId('identifyTopKWrap').hidden = verify;
        byId('recognitionModeLabel').textContent = verify ? '1:1 身份验证' : '1:N 人员检索';
    }

    async function submitRecognition(event) {
        event.preventDefault();
        clearNotice();
        const mode = byId('modeVerify').checked ? 'verify' : 'identify';
        const formData = new FormData();
        formData.append('mode', mode);
        if (mode === 'verify') {
            if (!byId('verifyFeature').value) {
                showNotice('请选择需要验证的人员', 'danger');
                return;
            }
            formData.append('feature_id', byId('verifyFeature').value);
        } else {
            formData.append('top_k', byId('topK').value);
        }
        try {
            recognizeAudio.appendTo(formData);
        } catch (error) {
            showNotice(error.message, 'danger');
            return;
        }

        const button = byId('recognizeSubmitBtn');
        setButtonBusy(button, true, '识别中');
        byId('recognitionEmpty').hidden = true;
        byId('recognitionResult').hidden = true;
        byId('recognitionLoading').hidden = false;
        const started = performance.now();
        try {
            const payload = await apiFetch(groupBaseUrl() + '/recognize', { method: 'POST', body: formData });
            payload.metrics.client.round_trip_ms = Math.round((performance.now() - started) * 100) / 100;
            renderRecognition(payload);
            updateDiagnostics(payload.metrics, recognizeAudio.prepared, payload.artifacts);
            log((mode === 'verify' ? '1:1 验证' : '1:N 检索') + '完成，SID ' + (payload.sid || '-'));
        } catch (error) {
            byId('recognitionEmpty').hidden = false;
            showNotice(error.message, 'danger');
            log(error.message, 'error');
        } finally {
            byId('recognitionLoading').hidden = true;
            setButtonBusy(button, false);
        }
    }

    function renderRecognition(payload) {
        const result = payload.result || {};
        const panel = byId('recognitionResult');
        panel.hidden = false;
        byId('recognitionSid').textContent = 'SID ' + (payload.sid || '-');
        const candidates = byId('recognitionCandidates');
        candidates.innerHTML = '';

        if (payload.mode === 'verify') {
            const score = Number(result.score);
            const passed = Number.isFinite(score) && score >= 0.6;
            panel.className = 'recognition-result ' + (passed ? 'result-pass' : 'result-reject');
            byId('recognitionHeadline').textContent = passed ? '验证通过' : '验证未通过';
            byId('recognitionScore').textContent = Number.isFinite(score) ? score.toFixed(2) : '-';
            byId('recognitionScoreLabel').textContent = '相似度';
            candidates.innerHTML = '<div class="result-detail"><span>目标人员</span><strong>' + escapeHtml(byId('verifyFeature').selectedOptions[0].textContent) + '</strong></div>';
        } else {
            const scoreList = Array.isArray(result.scoreList) ? result.scoreList : [];
            panel.className = 'recognition-result result-search';
            byId('recognitionHeadline').textContent = scoreList.length ? '已找到候选人员' : '未找到候选人员';
            byId('recognitionScore').textContent = scoreList.length ? Number(scoreList[0].score).toFixed(2) : '-';
            byId('recognitionScoreLabel').textContent = '最高相似度';
            candidates.innerHTML = scoreList.map(function(item, index) {
                return '<div class="candidate-row"><span class="candidate-rank">' + (index + 1) + '</span><div><strong>' + escapeHtml(item.featureInfo || item.featureId) + '</strong><code>' + escapeHtml(item.featureId || '') + '</code></div><span class="candidate-score">' + Number(item.score).toFixed(2) + '</span></div>';
            }).join('');
        }
    }

    function base64Blob(encoded, mimeType) {
        const binary = atob(encoded || '');
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
        return new Blob([bytes], { type: mimeType || 'audio/mpeg' });
    }

    function updateDiagnostics(metrics, prepared, artifacts) {
        const client = metrics.client || {};
        const server = metrics.server || {};
        const baseline = client.source_bytes || (prepared && prepared.metrics.source_bytes) || 0;
        const opusBytes = server.opus_bytes || client.opus_bytes || (prepared && prepared.metrics.opus_bytes) || 0;
        const lameBytes = server.lame_bytes || 0;
        byId('codecRows').innerHTML = [
            ['PCM/WAV', '浏览器本地基线', baseline, '100%', '不上传'],
            ['MSC Opus-WB', '浏览器 → Flask', opusBytes, ratio(opusBytes, baseline), '24 kbit/s'],
            ['LAME/MP3', 'Flask → 讯飞', lameBytes, ratio(lameBytes, baseline), '24 kbit/s'],
        ].map(function(row) {
            return '<tr><td><strong>' + row[0] + '</strong></td><td>' + row[1] + '</td><td class="text-end">' + formatBytes(row[2]) + '</td><td class="text-end">' + row[3] + '</td><td class="text-end">' + row[4] + '</td></tr>';
        }).join('');

        const timings = [
            ['浏览器 Opus 编码', client.encode_ms],
            ['完整浏览器往返', client.round_trip_ms],
            ['服务端 Opus 解码', server.decode_ms],
            ['服务端 LAME 编码', server.lame_encode_ms],
            ['讯飞 ISV 请求', server.isv_ms],
            ['服务端总耗时', server.total_ms],
        ];
        byId('timingRows').innerHTML = timings.map(function(item) {
            return '<tr><td>' + item[0] + '</td><td class="text-end"><strong>' + formatMs(item[1]) + '</strong></td></tr>';
        }).join('');
        byId('bandwidthSaved').textContent = server.upload_reduction_percent != null
            ? server.upload_reduction_percent.toFixed(1) + '%'
            : (baseline ? (100 - opusBytes / baseline * 100).toFixed(1) + '%' : '-');
        byId('diagnosticsEmpty').hidden = true;
        byId('diagnosticsContent').hidden = false;

        if (state.lameUrl) URL.revokeObjectURL(state.lameUrl);
        state.lameUrl = '';
        if (artifacts && artifacts.lame_base64) {
            state.lameUrl = URL.createObjectURL(base64Blob(artifacts.lame_base64, artifacts.mime_type));
            byId('downloadLame').href = state.lameUrl;
            byId('downloadLame').hidden = false;
        }
    }

    function bindEvents() {
        byId('createGroupBtn').addEventListener('click', createGroup);
        byId('refreshGroupBtn').addEventListener('click', function() { refreshFeatures(); });
        byId('deleteGroupBtn').addEventListener('click', deleteGroup);
        byId('groupId').addEventListener('change', saveGroupSettings);
        byId('groupName').addEventListener('change', saveGroupSettings);
        byId('featureForm').addEventListener('submit', submitFeature);
        byId('featureCancelBtn').addEventListener('click', resetFeatureForm);
        byId('featureRows').addEventListener('click', handleFeatureAction);
        byId('recognizeForm').addEventListener('submit', submitRecognition);
        document.querySelectorAll('input[name="recognizeMode"]').forEach(function(input) {
            input.addEventListener('change', updateRecognitionMode);
        });
        byId('clearNoticeBtn').addEventListener('click', clearNotice);
        byId('clearLogsBtn').addEventListener('click', function() {
            state.logs = [];
            renderLogs();
        });
    }

    function initialize() {
        loadGroupSettings();
        registerAudio = new AudioSlot('register');
        recognizeAudio = new AudioSlot('recognize');
        bindEvents();
        updateRecognitionMode();
        renderFeatures();
        renderLogs();
        const support = window.VoiceprintAudio.supportStatus();
        if (!support.webCodecsOpus) {
            showNotice('当前浏览器不支持 WebCodecs Opus，请使用最新版 Chrome 或 Edge', 'danger');
            log('WebCodecs Opus 不可用', 'error');
        } else {
            log('浏览器 Opus 编码能力就绪');
            refreshFeatures({ silent: true });
        }
        document.querySelectorAll('[data-bs-toggle="tooltip"]').forEach(function(element) {
            bootstrap.Tooltip.getOrCreateInstance(element);
        });
    }

    document.addEventListener('DOMContentLoaded', initialize);
})(window, document);
