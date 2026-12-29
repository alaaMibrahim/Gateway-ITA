# Mini app (backend + frontend) on top of the gateway

1. `node ../mini-gateway-sim.js`            (gateway, TCP 8020)
2. `node backend/server.js`                 (API on http://localhost:3100; env GW_HOST, GW_PORT, PORT)
3. open `frontend/index.html` in a browser  (or `npx serve frontend`)

API: `GET /api/health`, `GET /api/channels/{1|2|3}/read` returns header, stats (mean/rms/peak/peakFreqHz),
1024-sample waveform and a spectrum. Requests are serialised because the device handles one read at a time.
No dependencies. The app is intentionally naive (no data validation); that is part of what gets tested.
