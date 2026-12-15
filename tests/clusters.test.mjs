import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { clusterEntries, clusterTasks, requestClusters } from '../js/clusters.js';
import { readExport } from '../js/storage.js';

test('thematic practice covers each selected sense once, including future reviews', () => {
    const words = [
        { id: 'a', word: 'bank', translations: [
            { id: 'money', schedule: { nextReviewDate: '2099-12-31' } },
            { id: 'river', schedule: { nextReviewDate: '2000-01-01' } }
        ] },
        { id: 'b', word: 'bank', translations: [{ id: 'other' }] },
        { id: 'c', word: 'loan', translations: [{ id: 'loan1' }] }
    ];
    const saved = structuredClone(words);
    const tasks = clusterTasks(words, ['a', 'c', 'a']);
    assert.deepEqual(tasks.map(({ word, sense }) => [word.id, sense.id]),
        [['a', 'money'], ['a', 'river'], ['c', 'loan1']]);
    assert.deepEqual(words, saved);
});

test('an empty or deleted group never falls back to the whole dictionary', () => {
    const words = [{ id: 'outside', translations: [{ id: 'sense' }] }];
    assert.deepEqual(clusterTasks(words, []), []);
    assert.deepEqual(clusterTasks(words, ['deleted']), []);
});

test('cluster request sends only personal IDs and English spelling without mutating the imported state', async () => {
    const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
    assert.match(html, /<input id="clusterThreshold"[^>]*value="0\.70"/);
    const state = readExport(readFileSync(new URL('../demo-vocabulary.json', import.meta.url), 'utf8'));
    assert.equal(state.words.length, 38);
    const before = structuredClone(state);
    const entries = clusterEntries(state.words);
    const fetcher = async (url, options) => {
        assert.match(url, /\/api\/cluster$/);
        assert.equal(options.method, 'POST');
        const payload = JSON.parse(options.body);
        assert.deepEqual(payload.entries, before.words.map(word => ({ id: word.id, text: word.word })));
        assert.equal(payload.distance_threshold, 0.70);
        return { ok: true, json: async () => ({ groups: [] }) };
    };
    await requestClusters(entries, 0.70, undefined, fetcher);
    assert.deepEqual(state, before);
});

test('connection failures and missing model give different messages', async () => {
    await assert.rejects(requestClusters([], 0.70, undefined, async () => {
        throw new TypeError('fetch failed');
    }), /8000/);
    await assert.rejects(requestClusters([], 0.70, undefined, async () => ({ status: 503 })), /кэш/);
});
