'use strict';

(function initVoiceCloneAuth(root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) {
        module.exports = api;
    } else {
        root.VoiceCloneAuth = api;
    }
}(typeof globalThis !== 'undefined' ? globalThis : this, function createVoiceCloneAuth() {
    const STORAGE_KEYS = {
        appid: 'vc_appid',
        apikey: 'vc_apikey',
        apisecret: 'vc_apisecret',
    };

    function normalizeAuth(auth = {}) {
        return {
            appid: String(auth.appid || '').trim(),
            apikey: String(auth.apikey || '').trim(),
            apisecret: String(auth.apisecret || '').trim(),
        };
    }

    function resolveAuth(stored = {}, parent = {}, defaults = {}) {
        return normalizeAuth({
            appid: stored.appid || parent.appid || defaults.appid,
            apikey: stored.apikey || parent.apikey || defaults.apikey,
            apisecret: stored.apisecret || parent.apisecret || defaults.apisecret,
        });
    }

    function readStoredAuth(storage) {
        try {
            return normalizeAuth({
                appid: storage.getItem(STORAGE_KEYS.appid),
                apikey: storage.getItem(STORAGE_KEYS.apikey),
                apisecret: storage.getItem(STORAGE_KEYS.apisecret),
            });
        } catch (error) {
            return normalizeAuth();
        }
    }

    function writeStoredAuth(storage, auth) {
        const normalized = normalizeAuth(auth);
        try {
            Object.entries(STORAGE_KEYS).forEach(([field, key]) => {
                storage.setItem(key, normalized[field]);
            });
        } catch (error) {
            // Private browsing or storage policy may disable localStorage.
        }
        return normalized;
    }

    return { normalizeAuth, readStoredAuth, resolveAuth, writeStoredAuth };
}));
