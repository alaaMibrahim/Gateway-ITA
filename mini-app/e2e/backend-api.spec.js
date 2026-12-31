// @ts-check
import { test, expect } from '@playwright/test';

test('GET /api/health returns gateway status as JSON with CORS enabled', async ({ request }) => {
  const response = await request.get('/api/health');

  expect(response.status()).toBe(200);
  expect(response.headers()['content-type']).toContain('application/json');
  expect(response.headers()['access-control-allow-origin']).toBe('*');
  const health = await response.json();
  expect(health).toMatchObject({
    ok: true,
    gateway: '127.0.0.1:8020',
  });
  expect(typeof health.connected).toBe('boolean');
});

test('GET /api/channels/:channel/read returns decoded data for channels 1 through 4', async ({ request }) => {
  for (const channel of [1, 2, 3, 4]) {
    const response = await request.get(`/api/channels/${channel}/read`);

    expect(response.status()).toBe(200);
    expect(response.headers()['content-type']).toContain('application/json');
    expect(response.headers()['access-control-allow-origin']).toBe('*');

    const result = await response.json();
    expect(result.channel).toBe(channel);
    expect(Number.isNaN(Date.parse(result.timestamp))).toBe(false);
    expect(result.sampleRate).toBe(20480);
    expect(result.header).toMatchObject({
      channel,
      status: 0,
      traceLength: 4096,
      rpm: 1500,
    });
    expect(result.stats.mean).toBeCloseTo(0, 2);
    expect(result.stats.rms).toBeGreaterThan(0);
    expect(result.stats.peak).toBeGreaterThan(0);
    expect(result.stats.peakFreqHz).toBeCloseTo(25, 0);
    expect(result.waveform).toHaveLength(1024);
    expect(result.spectrum.values).toHaveLength(400);
    expect(result.waveform.every(Number.isFinite)).toBe(true);
    expect(result.spectrum.values.every(Number.isFinite)).toBe(true);
  }
});

test('OPTIONS returns a CORS preflight response', async ({ request }) => {
  const response = await request.fetch('/api/channels/1/read', { method: 'OPTIONS' });

  expect(response.status()).toBe(204);
  expect(response.headers()['access-control-allow-origin']).toBe('*');
});

test('unmatched API routes return a JSON 404', async ({ request }) => {
  for (const path of ['/api/not-a-route', '/api/channels/not-a-number/read']) {
    const response = await request.get(path);

    expect(response.status()).toBe(404);
    expect(response.headers()['content-type']).toContain('application/json');
    expect(await response.json()).toEqual({ error: 'not found' });
  }
});
