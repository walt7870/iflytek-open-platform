(function(window) {
    'use strict';

    const STORAGE_KEY = 'XF_VOICEPRINTS_V1';

    function normalize(record) {
        const featureId = String(record && (record.featureId || record.feature_id) || '').trim();
        if (!featureId) return null;
        const now = new Date().toISOString();
        return {
            featureId,
            name: String(record.name || '').trim() || '未命名声纹',
            uid: String(record.uid || '').trim(),
            createdAt: record.createdAt || now,
            updatedAt: record.updatedAt || now
        };
    }

    function getAll() {
        try {
            const parsed = JSON.parse(localStorage.getItem(STORAGE_KEY) || '[]');
            if (!Array.isArray(parsed)) return [];
            return parsed.map(normalize).filter(Boolean).sort(function(a, b) {
                return String(b.updatedAt).localeCompare(String(a.updatedAt));
            });
        } catch (error) {
            return [];
        }
    }

    function saveAll(records) {
        const normalized = records.map(normalize).filter(Boolean);
        localStorage.setItem(STORAGE_KEY, JSON.stringify(normalized));
        window.dispatchEvent(new CustomEvent('xfyun:voiceprints-changed', { detail: normalized }));
        return normalized;
    }

    function upsert(record) {
        const item = normalize(record);
        if (!item) throw new Error('featureId 不能为空');
        const records = getAll();
        const index = records.findIndex(function(entry) { return entry.featureId === item.featureId; });
        if (index >= 0) {
            item.createdAt = records[index].createdAt;
            records[index] = item;
        } else {
            records.push(item);
        }
        saveAll(records);
        return item;
    }

    function remove(featureId) {
        return saveAll(getAll().filter(function(item) { return item.featureId !== featureId; }));
    }

    window.XfVoiceprintStore = { STORAGE_KEY, getAll, saveAll, upsert, remove };
})(window);
