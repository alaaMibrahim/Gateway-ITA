// @ts-check
import { test, expect } from '@playwright/test';
import { pathToFileURL } from 'node:url';
import path from 'node:path';

const frontendUrl = pathToFileURL(path.resolve(__dirname, '../frontend/index.html')).href;
const sampleRead = {
  channel: 2,
  timestamp: '2026-01-01T12:00:00.000Z',
  sampleRate: 20480,
  header: { status: 0, channel: 2, traceLength: 4096, rpm: 1500 },
  stats: { mean: -0.01234, rms: 0.123456, peak: 0.2, peakFreqHz: 25 },
  waveform: Array.from({ length: 64 }, (_, i) => Math.sin(i / 5) * 0.2),
  spectrum: { binHz: 5, values: Array.from({ length: 400 }, (_, i) => i === 5 ? 0.2 : 0.01) },
};

test('initial page shows channel controls and chart areas', async ({ page }) => {
  await page.goto(frontendUrl);

  await expect(page.getByRole('heading', { name: 'Gateway Monitor' })).toBeVisible();
  await expect(page.locator('#api')).toHaveValue('http://localhost:3100');
  await expect(page.locator('#ch')).toBeVisible();
  await expect(page.locator('#ch option')).toHaveCount(3);
  await expect(page.getByRole('button', { name: 'Read' })).toBeVisible();
  await expect(page.locator('#auto')).toBeVisible();
  await expect(page.locator('#wf')).toBeVisible();
  await expect(page.locator('#sp')).toBeVisible();
});

test('reading a channel updates the statistics and draws both charts', async ({ page }) => {
  await page.route('http://localhost:3100/api/**', (route) =>
    route.fulfill({ json: sampleRead, headers: { 'Access-Control-Allow-Origin': '*' } }),
  );
  await page.goto(frontendUrl);
  await page.locator('#ch').selectOption('2');
  await page.getByRole('button', { name: 'Read' }).click();

  await expect(page.locator('#stats')).toContainText('0.1235 g');
  await expect(page.locator('#stats')).toContainText('0.0123 g');
  await expect(page.locator('#stats')).toContainText('1500 RPM');
  await expect(page.locator('#stats')).toContainText('OK');
  await expect(page.locator('#err')).toBeEmpty();

  for (const canvas of ['#wf', '#sp']) {
    const hasDrawing = await page.locator(canvas).evaluate((element) => {
      const context = element.getContext('2d');
      return context && [...context.getImageData(0, 0, element.width, element.height).data]
        .some((value) => value !== 0);
    });
    expect(hasDrawing).toBeTruthy();
  }
});

test('backend errors are displayed without hiding the page', async ({ page }) => {
  await page.route('http://localhost:3100/api/**', (route) =>
    route.fulfill({
      status: 502,
      json: { error: 'simulated gateway failure' },
      headers: { 'Access-Control-Allow-Origin': '*' },
    }),
  );
  await page.goto(frontendUrl);
  await page.getByRole('button', { name: 'Read' }).click();

  await expect(page.locator('#err')).toHaveText('Error: simulated gateway failure');
  await expect(page.getByRole('button', { name: 'Read' })).toBeVisible();
});