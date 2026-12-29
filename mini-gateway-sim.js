#!/usr/bin/env node
'use strict';
const net = require('net');
const fs = require('fs');
const path = require('path');

const PORT = parseInt(process.env.PORT || '8020', 10);
const FAULT = (process.env.FAULT || 'healthy').toLowerCase();
const SENS_MV_G = parseFloat(process.env.SENSITIVITY || '100');
const RPM = parseFloat(process.env.RPM || '1500');
const ADC_REF = 10;
const ADC_MAX = 8388607;
const EVENTS_LOG = process.env.EVAL_LOG || null;

const ALL_BUGS = ['B01', 'B02', 'B03', 'B04', 'B05', 'B06', 'B07', 'B08', 'B09', 'B10', 'B11', 'B12', 'B13'];
const bugEnv = (process.env.BUGS || 'all').toLowerCase();
const BUGS = new Set(bugEnv === 'all' ? ALL_BUGS : bugEnv === 'none' ? [] : bugEnv.toUpperCase().split(',').map((s) => s.trim()));

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const logEvent = (bug, msg) => {
  if (!EVENTS_LOG) return;
  fs.appendFileSync(EVENTS_LOG, `${new Date().toISOString()} [${bug}] ${msg}\n`);
};
const rand = () => {
  let u = 0;
  while (u === 0) u = Math.random();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * Math.random());
};

function faultSpectrum(fault) {
  const f1 = RPM / 60;
  switch (fault) {
    case 'imbalance': return { tones: [[f1, 1.2]], noise: 0.02, impacts: null };
    case 'misalignment': return { tones: [[f1, 0.3], [2 * f1, 0.7], [3 * f1, 0.4]], noise: 0.02, impacts: null };
    case 'bearing': return { tones: [[f1, 0.1]], noise: 0.05, impacts: { freq: 3.58 * f1 * 1.0, amp: 2.0, ring: 3000 } };
    default: return { tones: [[f1, 0.08]], noise: 0.01, impacts: null };
  }
}

function genSignalG(n, fs_, spec, phaseOffset = 0) {
  const out = new Float64Array(n);
  for (let i = 0; i < n; i++) {
    const t = i / fs_;
    let v = 0;
    for (const [f, a] of spec.tones) v += a * Math.sin(2 * Math.PI * f * t + phaseOffset);
    v += spec.noise * rand();
    out[i] = v;
  }
  if (spec.impacts) {
    const period = Math.round(fs_ / spec.impacts.freq);
    for (let s = 0; s < n; s += period) {
      for (let k = 0; k < 200 && s + k < n; k++) {
        out[s + k] += spec.impacts.amp * Math.exp(-k / 25) * Math.sin(2 * Math.PI * spec.impacts.ring * (k / fs_));
      }
    }
  }
  return out;
}

const spec = faultSpectrum(FAULT);

class Device {
  constructor(sock) {
    this.sock = sock;
    this.cfg = { ch: 1, ga: 1, sp: 0, sr: 25600, tl: 8192 };
    this.reads = {};
    this.acq = {};
    this.lastBlock = {};
    this.totalBd = 0;
  }

  bump(ch) { this.reads[ch] = (this.reads[ch] || 0) + 1; return this.reads[ch]; }

  async handle(raw) {
    const cmds = raw.split(';').map((s) => s.trim()).filter(Boolean);
    const replies = [];
    for (const c of cmds) {
      const r = await this.exec(c);
      if (r !== null) replies.push(r);
    }
    if (replies.length) this.sock.write(replies.join('\r') + '\r', 'ascii');
  }

  async exec(cmd) {
    const [name, ...rest] = cmd.split(/\s+/);
    const arg = rest.join(' ');
    const key = name.toUpperCase();
    const c = this.cfg;
    switch (key) {
      case 'ID?': return 'ID=MINI-SIM,FW=1.0.3';
      case 'CH': {
        const n = parseInt(arg, 10);
        if (BUGS.has('B13') && (n < 1 || n > 4)) { logEvent('B13', `CH ${n} silently accepted`); c.ch = n; return null; }
        if (n < 1 || n > 4) return 'ERR=BAD_CHANNEL';
        c.ch = n; return 'OK';
      }
      case 'GA': c.ga = parseFloat(arg) || 1; return 'OK';
      case 'SP': c.sp = parseInt(arg, 10) || 0; return 'OK';
      case 'SR': c.sr = parseInt(arg, 10) || 25600; return 'OK';
      case 'TL': c.tl = parseInt(arg, 10) || 8192; return 'OK';
      case 'HF': case 'BF': return 'OK';
      case 'CH?': return `CH:${c.ch}`;
      case 'AQ': {
        const ms = Math.min(c.tl / c.sr * 1000, 3000);
        await sleep(ms);
        this.acq[c.ch] = true;
        return 'OK';
      }
      case 'AP?': return this.processPoint();
      case 'BD?': await this.sendBinary(); return null;
      default: return 'ERR=UNKNOWN_CMD';
    }
  }

  processPoint() {
    const n = this.bump('ap' + this.cfg.ch);
    let v = 4 + Math.sin(n / 3) * 0.2 + rand() * 0.02;
    if (BUGS.has('B12') && n % 4 === 0) { logEvent('B12', `AP? returned negative value on CH${this.cfg.ch}`); v = -v; }
    return `AP=${v.toFixed(4)}`;
  }

  async sendBinary() {
    const c = this.cfg;
    const ch = c.ch;
    const n = this.bump(ch);
    this.totalBd++;
    const sr = c.sr;
    const tl = c.tl;
    let status = 0;
    const rangeByte = 1;

    if (BUGS.has('B09') && this.totalBd % 15 === 0) {
      logEvent('B09', `Connection dropped on BD? #${this.totalBd}`);
      this.sock.destroy();
      return;
    }

    let genCh = ch;
    if (BUGS.has('B01') && ch === 2) { genCh = 3; logEvent('B01', 'CH2 request answered with CH3 data/header'); }
    const headerCh = BUGS.has('B01') && ch === 2 ? 3 : ch;

    let samples;
    const frozen = BUGS.has('B03') && ch === 1 && n > 3 && this.lastBlock[ch];
    if (frozen) {
      samples = this.lastBlock[ch];
      logEvent('B03', `CH1 frozen sensor: identical block re-sent on read #${n}`);
    } else {
      const genSr = BUGS.has('B05') ? 25600 : sr;
      if (BUGS.has('B05') && sr !== 25600) logEvent('B05', `SR ${sr} ignored, tones generated assuming 25600`);
      let g = genSignalG(tl, genSr, spec, genCh);
      const sensEff = SENS_MV_G / 1000;
      let gain = 1;
      if (BUGS.has('B02') && ch === 3) { gain = 2; logEvent('B02', 'CH3 amplitude x2 (gain/scale error)'); }
      if (BUGS.has('B06') && ch === 1) { for (let i = 0; i < g.length; i++) g[i] += 0.8; logEvent('B06', 'CH1 DC offset +0.8g'); }
      if (BUGS.has('B04') && ch === 2) logEvent('B04', 'CH2 hard clipping at 60% of natural peak');
      let clipAt = 0;
      if (BUGS.has('B04') && ch === 2) { for (let i = 0; i < g.length; i++) clipAt = Math.max(clipAt, Math.abs(g[i])); clipAt *= 0.6; }
      samples = new Int32Array(tl);
      for (let i = 0; i < tl; i++) {
        let v = g[i] * gain;
        if (BUGS.has('B04') && ch === 2) v = Math.max(-clipAt, Math.min(clipAt, v));
        samples[i] = Math.round((v * sensEff / ADC_REF) * ADC_MAX);
      }
      if (BUGS.has('B07') && ch === 3 && n > 3) {
        samples.fill(0);
        logEvent('B07', `CH3 dead sensor: all zeros on read #${n}`);
      }
      this.lastBlock[ch] = samples;
    }

    if (BUGS.has('B08') && ch === 2 && n % 5 === 0) { status = 2; logEvent('B08', `CH2 status byte=2 (overload) on read #${n}`); }

    const header = Buffer.alloc(16);
    header.writeUInt8(status, 3);
    header.writeUInt8(rangeByte, 4);
    header.writeUInt8(headerCh, 6);
    header.writeUInt32BE(tl, 8);
    header.writeFloatBE(RPM, 12);

    let body = Buffer.alloc(samples.length * 4);
    for (let i = 0; i < samples.length; i++) body.writeInt32BE(samples[i], i * 4);

    if (BUGS.has('B10') && n % 4 === 0) {
      body = body.subarray(0, body.length - 4);
      logEvent('B10', `Truncated block (tl=${tl}, sent ${samples.length - 1}) on CH${ch} read #${n}`);
    }

    const full = Buffer.concat([header, body]);

    if (ch === 1 && n % 6 === 0 && BUGS.has('B11')) {
      const half = Math.floor(full.length / 2);
      logEvent('B11', `CH1 read #${n}: 600ms stall mid-block (exceeds inter-chunk timeout)`);
      this.sock.write(full.subarray(0, half));
      await sleep(600);
      this.sock.write(full.subarray(half));
      return;
    }
    this.sock.write(full);
  }
}

const server = net.createServer((sock) => {
  console.log(`[sim] client connected ${sock.remoteAddress}`);
  const dev = new Device(sock);
  let buf = '';
  let chain = Promise.resolve();
  sock.on('data', (d) => {
    buf += d.toString('ascii');
    let idx;
    while ((idx = buf.indexOf('\r')) !== -1) {
      const line = buf.slice(0, idx).trim();
      buf = buf.slice(idx + 1);
      if (line) chain = chain.then(() => dev.handle(line)).catch((e) => console.error('[sim] error', e.message));
    }
  });
  sock.on('close', () => console.log('[sim] client disconnected'));
  sock.on('error', () => {});
});

server.listen(PORT, '0.0.0.0', () => {
  console.log(`[sim] mini gateway listening on :${PORT} fault=${FAULT} rpm=${RPM} sens=${SENS_MV_G}mV/g`);
  console.log('[sim] ready');
});
