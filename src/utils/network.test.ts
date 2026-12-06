import test from 'node:test';
import assert from 'node:assert/strict';
import { fetchWithNetworkRetry, formatNetworkErrorMessage } from './network.ts';

test('fetchWithNetworkRetry recovers on transient TypeError Failed to fetch', async () => {
  let calls = 0;
  const mockFetch = (async () => {
    calls += 1;
    if (calls === 1) {
      throw new TypeError('Failed to fetch');
    }
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  }) as typeof fetch;

  const res = await fetchWithNetworkRetry('/api/status', { retries: 1, retryDelayMs: 5 }, mockFetch);
  assert.equal(calls, 2);
  assert.equal(res.status, 200);
});

test('fetchWithNetworkRetry does not retry 401 responses', async () => {
  let calls = 0;
  const mockFetch = (async () => {
    calls += 1;
    return new Response(JSON.stringify({ error: 'unauthorized' }), { status: 401 });
  }) as typeof fetch;

  const res = await fetchWithNetworkRetry('/api/status', { retries: 2, retryDelayMs: 5 }, mockFetch);
  assert.equal(calls, 1);
  assert.equal(res.status, 401);
});

test('fetchWithNetworkRetry retries 502 once and succeeds on 200', async () => {
  let calls = 0;
  const mockFetch = (async () => {
    calls += 1;
    if (calls === 1) return new Response('bad gateway', { status: 502 });
    return new Response('ok', { status: 200 });
  }) as typeof fetch;

  const res = await fetchWithNetworkRetry('/api/status', { retries: 1, retryDelayMs: 5 }, mockFetch);
  assert.equal(calls, 2);
  assert.equal(res.status, 200);
});

test('formatNetworkErrorMessage translates Failed to fetch and AbortError cleanly', () => {
  const msg1 = formatNetworkErrorMessage(new TypeError('Failed to fetch'));
  assert.ok(msg1.includes('不影响服务器 24 小时机器人继续运行'));

  const abortErr = new Error('The operation was aborted');
  abortErr.name = 'AbortError';
  const msg2 = formatNetworkErrorMessage(abortErr);
  assert.ok(msg2.includes('连接临时中断'));
});
