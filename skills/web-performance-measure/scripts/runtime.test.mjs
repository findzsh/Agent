import assert from 'node:assert/strict';
import test from 'node:test';
import { CdpConnection, CpuSampler } from './measure.mjs';

class SilentSocket extends EventTarget {
  readyState = 1;
  send() {}
  close() { this.readyState = 3; }
}

test('CDP 请求在没有响应时超时并清理 pending', async () => {
  const connection = new CdpConnection(new SilentSocket(), 15);
  const result = connection.call('Runtime.enable').then(() => 'resolved', () => 'rejected');
  const outcome = await Promise.race([result, new Promise(resolve => setTimeout(() => resolve('hung'), 80))]);
  connection.close();
  assert.equal(outcome, 'rejected');
  assert.equal(connection.pending.size, 0);
});

test('主动关闭连接立即拒绝所有 pending 请求', async () => {
  const connection = new CdpConnection(new SilentSocket());
  const result = connection.call('Runtime.enable').catch(() => 'closed');
  connection.close();
  assert.equal(connection.pending.size, 0);
  assert.equal(await result, 'closed');
  await assert.rejects(connection.call('Runtime.enable'));
});

test('停止采样后不再采样且重复 stop 不新增请求', async () => {
  let calls = 0;
  const sampler = new CpuSampler({call: async () => { calls++; return {processInfo: []}; }}, 10);
  await sampler.start();
  await sampler.stop();
  const count = calls;
  await sampler.stop();
  await new Promise(resolve => setTimeout(resolve, 30));
  assert.equal(calls, count);
});
