import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
const exec = promisify(execFile);
const cli = fileURLToPath(new URL('./measure.mjs', import.meta.url));

test('真实 CLI 产物脱敏，成功与超时路径均正常退出', async () => {
  const server = createServer((req, res) => {
    res.setHeader('Content-Type', 'text/html');
    res.end('<!doctype html><html lang="zh"><meta name="viewport" content="width=device-width"><title>本地测试</title><main>ready</main>');
  }).listen(0, '127.0.0.1');
  await once(server, 'listening');
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'measure-regression-'));
  const url = `http://127.0.0.1:${server.address().port}/?token=fixtureCredential#access_token=fragmentCredential`;
  try {
    const result = await exec(process.execPath, [cli, '--url', url, '--runs', '1', '--profile', 'mobile', '--settled-ms', '300', '--sampling-ms', '100', '--timeout-ms', '20000', '--output', directory], { timeout: 45000, maxBuffer: 2e6 });
    const summary = JSON.parse(await fs.readFile(path.join(directory, 'summary.json'), 'utf8'));
    assert.equal(summary.execution.validRuns, 1);
    assert.ok(summary.runs[0].cpu.settled.chrome);
    const files = ['report.md', 'summary.json', 'environment.json', 'runs/run-01.json', 'errors/failed-runs.json'];
    const content = result.stdout + result.stderr + (await Promise.all(files.map(file => fs.readFile(path.join(directory, file), 'utf8')))).join('');
    for (const secret of ['fixtureCredential', 'fragmentCredential', 'data:image/']) assert.ok(!content.includes(secret), secret);
    await assert.rejects(exec(process.execPath, [cli, '--url', url, '--runs', '1', '--timeout-ms', '1', '--output', path.join(directory, 'failed')], { timeout: 15000 }), error => {
      assert.equal(error.killed, false);
      assert.equal(error.code, 1);
      assert.ok(!(error.stdout + error.stderr).includes('fixtureCredential'));
      return true;
    });
  } finally {
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
    await fs.rm(directory, {recursive:true, force:true});
  }
});
