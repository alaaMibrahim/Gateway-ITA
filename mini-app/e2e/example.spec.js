// @ts-check
import { test, expect } from '@playwright/test';

test('health endpoint reports the backend and gateway', async ({ request }) => {
  const response = await request.get('/api/health');

  await expect(response).toBeOK();
  const health = await response.json();
  expect(health).toMatchObject({
    ok: true,
    gateway: '127.0.0.1:8020',
  });
  expect(typeof health.connected).toBe('boolean');
});

test('valid channel reads return decoded waveform and spectrum data', async ({ request }) => {
  for (const channel of [1, 2, 3, 4]) {
    const response = await request.get(`/api/channels/${channel}/read`);

    await expect(response).toBeOK();
    const result = await response.json();
    expect(result.channel).toBe(channel);
    expect(result.sampleRate).toBe(20480);
    expect(result.header).toMatchObject({ channel, status: 0, traceLength: 4096 });
    expect(result.header.rpm).toBe(1500);
    expect(result.waveform).toHaveLength(1024);
    expect(result.spectrum.values).toHaveLength(400);
    expect(result.stats.mean).toBeCloseTo(0, 2);
    expect(result.stats.rms).toBeGreaterThan(0);
    expect(result.stats.peakFreqHz).toBeCloseTo(25, 0);
  }
});

test('invalid channels are rejected without affecting later reads', async ({ request }) => {
  for (const channel of [0, 5]) {
    const response = await request.get(`/api/channels/${channel}/read`);
    expect(response.status()).toBe(400);
    expect(await response.json()).toEqual({ error: 'channel must be between 1 and 4' });
  }

  const validRead = await request.get('/api/channels/1/read');
  await expect(validRead).toBeOK();
});

test('unknown API routes return a JSON 404', async ({ request }) => {
  const response = await request.get('/api/not-a-route');
  expect(response.status()).toBe(404);
  expect(await response.json()).toEqual({ error: 'not found' });
});

test('concurrent channel reads stay matched to their requested channels', async ({ request }) => {
  const responses = await Promise.all([1, 2, 3, 4].map((channel) =>
    request.get(`/api/channels/${channel}/read`),
  ));

  for (let index = 0; index < responses.length; index++) {
    await expect(responses[index]).toBeOK();
    const result = await responses[index].json();
    expect(result.channel).toBe(index + 1);
    expect(result.header.channel).toBe(index + 1);
  }
});