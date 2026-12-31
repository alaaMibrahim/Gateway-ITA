# Mini app (backend + frontend) on top of the gateway

1. `node ../mini-gateway-sim.js`            (gateway, TCP 8020)
2. `node backend/server.js`                 (API on http://localhost:3100; env GW_HOST, GW_PORT, PORT)
3. open `frontend/index.html` in a browser  (or `npx serve frontend`)

API: `GET /api/health`, `GET /api/channels/{1|2|3|4}/read` returns header, stats (mean/rms/peak/peakFreqHz),
1024-sample waveform and a spectrum. Requests are serialised because the device handles one read at a time.
The API rejects channels outside 1–4 before contacting the gateway. The frontend currently offers channels 1–3.

## Playwright tests

Install dependencies and the browser binaries once with `npm install` and `npx playwright install`.
Run `npm test` from this directory. Playwright starts the gateway simulator with its faults disabled
and starts the API automatically, then runs the backend integration tests and frontend UI tests.
Cases for direct gateway commands such as `ID?` and `AP?` are not exposed through this API and are
not covered by these end-to-end tests.
