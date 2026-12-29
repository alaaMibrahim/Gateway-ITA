'use strict';
const http = require('http');
const net = require('net');

const PORT = parseInt(process.env.PORT || '3100', 10);
const GW_HOST = process.env.GW_HOST || '127.0.0.1';
const GW_PORT = parseInt(process.env.GW_PORT || '8020', 10);
const SENS_V_PER_G = 0.1;
const SR = 20480;
const TL = 4096;

let sock = null;
let queue = Promise.resolve();

function connect() {
  return new Promise((resolve, reject) => {
    const s = net.connect(GW_PORT, GW_HOST);
    s.once('connect', () => { s.on('error', () => {}); s.on('close', () => { if (sock === s) sock = null; }); resolve(s); });
    s.once('error', reject);
  });
}

function receive(s, timeout) {
  return new Promise((resolve, reject) => {
    let buf = Buffer.alloc(0), idle, abs;
    const done = (err) => { clearTimeout(idle); clearTimeout(abs); s.off('data', on); err ? reject(err) : resolve(buf); };
    const on = (d) => { buf = Buffer.concat([buf, d]); clearTimeout(abs); clearTimeout(idle); idle = setTimeout(() => done(), 250); };
    abs = setTimeout(() => done(new Error('device timeout')), timeout);
    s.on('data', on);
  });
}

async function cmd(c, timeout = 2000) {
  sock.write(`${c} \r`, 'ascii');
  return (await receive(sock, timeout)).toString('ascii').trim();
}

function fft(re) {
  const n = re.length, im = new Float64Array(n), x = Float64Array.from(re);
  for (let i = 1, j = 0; i < n; i++) {
    let bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) { [x[i], x[j]] = [x[j], x[i]]; }
  }
  for (let len = 2; len <= n; len <<= 1) {
    const ang = -2 * Math.PI / len;
    for (let i = 0; i < n; i += len) {
      for (let k = 0; k < len / 2; k++) {
        const wr = Math.cos(ang * k), wi = Math.sin(ang * k);
        const a = i + k, b = i + k + len / 2;
        const tr = x[b] * wr - im[b] * wi, ti = x[b] * wi + im[b] * wr;
        x[b] = x[a] - tr; im[b] = im[a] - ti; x[a] += tr; im[a] += ti;
      }
    }
  }
  const mag = new Array(n / 2);
  for (let i = 0; i < n / 2; i++) mag[i] = (2 / n) * Math.hypot(x[i], im[i]);
  return mag;
}

async function readChannel(ch) {
  if (!sock) sock = await connect();
  await cmd(`CH ${ch}; GA 1; SP 0; SR ${SR}; TL ${TL}`);
  await cmd('AQ', 8000);
  sock.write('BD?\r', 'ascii');
  const buf = await receive(sock, 5000);
  const samples = [];
  let off = 0, header = null;
  while (off + 16 <= buf.length) {
    const h = { status: buf.readUInt8(off + 3), channel: buf.readUInt8(off + 6), traceLength: buf.readUInt32BE(off + 8), rpm: buf.readFloatBE(off + 12) };
    if (off + 16 + h.traceLength * 4 > buf.length) break;
    header = header || h;
    for (let i = 0; i < h.traceLength; i++) samples.push(buf.readInt32BE(off + 16 + i * 4) * 10 / (8388607 * SENS_V_PER_G));
    off += 16 + h.traceLength * 4;
  }
  if (!samples.length) throw new Error('no data received');
  const n = samples.length;
  const mean = samples.reduce((a, b) => a + b, 0) / n;
  const rms = Math.sqrt(samples.reduce((a, b) => a + b * b, 0) / n);
  const peak = Math.max(...samples.map(Math.abs));
  const pow2 = 2 ** Math.floor(Math.log2(n));
  const spectrum = fft(samples.slice(0, pow2));
  const binHz = SR / pow2;
  let pk = 1;
  for (let i = 2; i < spectrum.length; i++) if (spectrum[i] > spectrum[pk]) pk = i;
  return {
    channel: ch, timestamp: new Date().toISOString(), sampleRate: SR, header,
    stats: { mean, rms, peak, peakFreqHz: pk * binHz },
    waveform: samples.slice(0, 1024),
    spectrum: { binHz, values: spectrum.slice(0, 400) },
  };
}

const json = (res, code, body) => {
  res.writeHead(code, { 'Content-Type': 'application/json', 'Access-Control-Allow-Origin': '*' });
  res.end(JSON.stringify(body));
};

http.createServer((req, res) => {
  const url = new URL(req.url, 'http://x');
  if (req.method === 'OPTIONS') return json(res, 204, {});
  if (url.pathname === '/api/health') return json(res, 200, { ok: true, gateway: `${GW_HOST}:${GW_PORT}`, connected: !!sock });
  const m = url.pathname.match(/^\/api\/channels\/(\d+)\/read$/);
  if (m) {
    const ch = parseInt(m[1], 10);
    queue = queue.then(() => readChannel(ch)).then(
      (r) => json(res, 200, r),
      (e) => { if (sock) { sock.destroy(); sock = null; } json(res, 502, { error: e.message }); },
    );
    return;
  }
  json(res, 404, { error: 'not found' });
}).listen(PORT, () => console.log(`[backend] http://localhost:${PORT} -> gateway ${GW_HOST}:${GW_PORT}`));
