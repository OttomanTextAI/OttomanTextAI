// Frontend session-auth tests for fetchWithTimeout (app.js).
//
// Runs the code between the "<session-auth>" markers in app.js against a
// fake fetch / localStorage. No dependencies:
//   node --test tests/frontend/fetch_auth.test.mjs
// (also run from pytest by tests/test_frontend_auth.py).

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const APP_JS = new URL('../../app.js', import.meta.url);
const BACKEND = 'https://ottoman-text-ai.onrender.com';

function sessionAuthSource() {
    const source = readFileSync(APP_JS, 'utf8');
    const start = source.indexOf('// <session-auth>');
    const end = source.indexOf('// </session-auth>');
    assert.ok(start !== -1 && end > start, 'session-auth markers missing in app.js');
    return source.slice(start, end);
}

const SOURCE = sessionAuthSource();

function makeEnv(server, { authToken = null } = {}) {
    const store = new Map();
    const env = {
        calls: [],
        alerts: [],
        cleared: 0,
        state: { authToken },
        localStorage: {
            getItem: (key) => (store.has(key) ? store.get(key) : null),
            setItem: (key, value) => store.set(key, String(value)),
            removeItem: (key) => store.delete(key),
        },
    };
    let issued = 0;
    env.issue = () => `g${++issued}`;
    env.fetch = async (url, options = {}) => {
        const headers = new Headers(options.headers || {});
        env.calls.push({ url, auth: headers.get('Authorization') });
        await new Promise((resolve) => setTimeout(resolve, 5));
        const reply = server(url, headers.get('Authorization'), env);
        return new Response(JSON.stringify(reply.body), {
            status: reply.status,
            headers: { 'Content-Type': 'application/json', ...(reply.headers || {}) },
        });
    };
    const factory = new Function(
        'API_BASE_URL', 'state', 'localStorage', 'fetch', 'window', 'alert', 'clearAuthSession',
        `${SOURCE}\nreturn { fetchWithTimeout };`
    );
    env.api = factory(
        BACKEND, env.state, env.localStorage, env.fetch,
        { location: { href: 'https://ottomantextai.github.io/' } },
        (message) => env.alerts.push(message),
        () => { env.cleared += 1; env.state.authToken = null; }
    );
    env.count = (path) => env.calls.filter((call) => new URL(call.url).pathname === path).length;
    return env;
}

// Server that issues guest tokens and accepts only the ones it issued.
function guestServer(valid = new Set()) {
    return (url, auth, env) => {
        if (url.endsWith('/api/auth/guest')) {
            const token = env.issue();
            valid.add(token);
            return { status: 200, body: { token, expires_in: 21600 } };
        }
        if (!auth) return { status: 401, body: { code: 'guest_token_required' } };
        const token = auth.slice('Bearer '.length);
        if (token.startsWith('m')) {
            return token === 'm-ok'
                ? { status: 200, body: {} }
                : { status: 401, body: { code: 'member_token_expired' } };
        }
        return valid.has(token)
            ? { status: 200, body: {} }
            : { status: 401, body: { code: 'guest_token_expired' } };
    };
}

const rateLimited = {
    status: 429,
    body: { code: 'rate_limited', scope: 'translate', retry_after: 30, error: 'limit' },
    headers: { 'Retry-After': '30' },
};

test('concurrent guest requests share one token request', async () => {
    const env = makeEnv(guestServer());
    const responses = await Promise.all(
        [1, 2, 3, 4, 5].map(() => env.api.fetchWithTimeout(`${BACKEND}/api/ai/ask`, { method: 'POST' }))
    );
    assert.ok(responses.every((response) => response.status === 200));
    assert.equal(env.count('/api/auth/guest'), 1);
});

test('expired guest token: one renewal and one retry per request, even concurrently', async () => {
    const valid = new Set();
    const env = makeEnv(guestServer(valid));
    await env.api.fetchWithTimeout(`${BACKEND}/api/ai/ask`, { method: 'POST' });
    valid.clear();
    env.calls.length = 0;

    const responses = await Promise.all(
        [1, 2, 3].map(() => env.api.fetchWithTimeout(`${BACKEND}/api/translate`, { method: 'POST', body: 'x' }))
    );
    assert.ok(responses.every((response) => response.status === 200));
    assert.equal(env.count('/api/auth/guest'), 1);
    assert.equal(env.count('/api/translate'), 6);
});

test('a server that keeps rejecting gets at most one retry', async () => {
    const env = makeEnv((url, auth, env) => (
        url.endsWith('/api/auth/guest')
            ? { status: 200, body: { token: env.issue(), expires_in: 21600 } }
            : { status: 401, body: { code: 'guest_token_invalid' } }
    ));
    const response = await env.api.fetchWithTimeout(`${BACKEND}/api/ai/ask`, { method: 'POST' });
    assert.equal(response.status, 401);
    assert.equal(env.count('/api/ai/ask'), 2);
});

test('no token is sent to third-party or non-allowlisted addresses', async () => {
    const env = makeEnv(guestServer(), { authToken: 'm-ok' });
    for (const url of [
        'https://evil.example/api/ai/ask',
        'https://ottoman-text-ai.onrender.com.evil.example/api/ai/ask',
        'http://ottoman-text-ai.onrender.com/api/ai/ask',
        `${BACKEND}/api/auth/me`,
        `${BACKEND}/api/documents`,
        `${BACKEND}/api/ai/askx`,
    ]) {
        await env.api.fetchWithTimeout(url, {});
    }
    assert.ok(env.calls.every((call) => call.auth === null), JSON.stringify(env.calls));
});

test('member token is attached and no guest token is requested', async () => {
    const env = makeEnv(guestServer(), { authToken: 'm-ok' });
    await env.api.fetchWithTimeout(`${BACKEND}/api/ai/ask?x=1`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
    });
    assert.deepEqual(env.calls.map((call) => call.auth), ['Bearer m-ok']);
});

test('expired member session is cleared once and never retried as guest', async () => {
    const env = makeEnv(guestServer(), { authToken: 'm-old' });
    const responses = await Promise.all(
        [1, 2, 3].map(() => env.api.fetchWithTimeout(`${BACKEND}/api/ai/ask`, { method: 'POST' }))
    );
    assert.ok(responses.every((response) => response.status === 401));
    assert.equal(env.cleared, 1);
    assert.equal(env.alerts.length, 1);
    assert.ok(env.calls.every((call) => call.auth === 'Bearer m-old'));
});

test("caller's own Authorization header is kept", async () => {
    const env = makeEnv(guestServer());
    await env.api.fetchWithTimeout(`${BACKEND}/api/ai/ask`, { headers: { Authorization: 'Bearer custom' } });
    assert.deepEqual(env.calls.map((call) => call.auth), ['Bearer custom']);
});

test('if no guest token can be obtained the request is sent without one', async () => {
    const env = makeEnv((url) => (
        url.endsWith('/api/auth/guest') ? { status: 503, body: {} } : { status: 200, body: {} }
    ));
    const response = await env.api.fetchWithTimeout(`${BACKEND}/api/ai/ask`, {});
    assert.equal(response.status, 200);
    assert.equal(env.calls.at(-1).auth, null);
});

test('429 for a guest: no retry and no token renewal', async () => {
    const valid = new Set();
    const server = guestServer(valid);
    const env = makeEnv((url, auth, env) => (
        url.endsWith('/api/auth/guest') ? server(url, auth, env) : rateLimited
    ));
    const response = await env.api.fetchWithTimeout(`${BACKEND}/api/translate`, { method: 'POST' });
    assert.equal(response.status, 429);
    assert.equal(env.count('/api/translate'), 1);
    assert.equal(env.count('/api/auth/guest'), 1); // the initial token only
    assert.equal((await response.json()).code, 'rate_limited');
});

test('429 on guest token issuance: no loop, request goes out once without token', async () => {
    const env = makeEnv((url) => (url.endsWith('/api/auth/guest') ? rateLimited : { status: 200, body: {} }));
    const response = await env.api.fetchWithTimeout(`${BACKEND}/api/ai/ask`, {});
    assert.equal(response.status, 200);
    assert.equal(env.count('/api/auth/guest'), 1);
    assert.equal(env.count('/api/ai/ask'), 1);
});

test('429 for a member: session kept, no retry, no guest fallback', async () => {
    const env = makeEnv(() => rateLimited, { authToken: 'm-ok' });
    const response = await env.api.fetchWithTimeout(`${BACKEND}/api/ai/ask`, { method: 'POST' });
    assert.equal(response.status, 429);
    assert.equal(env.cleared, 0);
    assert.equal(env.alerts.length, 0);
    assert.equal(env.state.authToken, 'm-ok');
    assert.deepEqual(env.calls.map((call) => call.auth), ['Bearer m-ok']);
});
