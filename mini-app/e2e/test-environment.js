'use strict';

const { spawn } = require('node:child_process');
const net = require('node:net');
const path = require('node:path');

const appDir = path.resolve(__dirname, '..');
const repoDir = path.resolve(appDir, '..');
const simulator = spawn(process.execPath, [path.join(repoDir, 'mini-gateway-sim.js')], {
  cwd: repoDir,
  env: { ...process.env, PORT: '8020', BUGS: 'none' },
  stdio: 'inherit',
});

let backend;
let shuttingDown = false;

function waitForGateway() {
  return new Promise((resolve, reject) => {
    const deadline = Date.now() + 10_000;
    const connect = () => {
      if (simulator.exitCode !== null) {
        reject(new Error(`Gateway simulator exited with code ${simulator.exitCode}`));
        return;
      }

      const socket = net.connect(8020, '127.0.0.1');
      socket.once('connect', () => {
        socket.destroy();
        resolve();
      });
      socket.once('error', () => {
        socket.destroy();
        if (Date.now() >= deadline) {
          reject(new Error('Gateway simulator did not start listening on port 8020'));
        } else {
          setTimeout(connect, 100);
        }
      });
    };
    connect();
  });
}

function shutdown() {
  if (shuttingDown) return;
  shuttingDown = true;
  if (backend && backend.exitCode === null) backend.kill();
  if (simulator.exitCode === null) simulator.kill();
}

process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
process.on('exit', shutdown);

waitForGateway().then(() => {
  if (shuttingDown) return;
  backend = spawn(process.execPath, [path.join(appDir, 'backend', 'server.js')], {
    cwd: appDir,
    env: { ...process.env, PORT: '3100', GW_HOST: '127.0.0.1', GW_PORT: '8020' },
    stdio: 'inherit',
  });
  backend.once('exit', (code) => {
    if (!shuttingDown) {
      console.error(`Backend exited unexpectedly with code ${code}`);
      shutdown();
      process.exitCode = 1;
    }
  });
}).catch((error) => {
  console.error(error.message);
  shutdown();
  process.exitCode = 1;
});
