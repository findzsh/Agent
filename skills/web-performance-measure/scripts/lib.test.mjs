import assert from 'node:assert/strict';
import test from 'node:test';
import {
  aggregateMetric,
  percentile,
  sanitizeUrl,
  summarizeCpuSamples,
  summarizeResources,
} from './lib.mjs';

test('percentile 使用线性插值', () => {
  assert.equal(percentile([1, 2, 3, 4, 5], 0.75), 4);
  assert.equal(percentile([1, 3], 0.5), 2);
});

test('aggregateMetric 忽略非有限值', () => {
  assert.deepEqual(aggregateMetric([3, undefined, 1, Number.NaN, 2]), {
    samples: 3,
    median: 2,
    p75: 2.5,
    min: 1,
    max: 3,
  });
});

test('sanitizeUrl 隐藏敏感参数', () => {
  assert.equal(
    sanitizeUrl('https://example.com/a?token=secret&page=2&signature=abc'),
    'https://example.com/a?token=REDACTED&page=2&signature=REDACTED',
  );
});

test('summarizeCpuSamples 统计多进程 CPU', () => {
  const samples = [
    { timestampMs: 0, processes: [{ id: 1, type: 'browser', cpuTime: 1 }, { id: 2, type: 'renderer', cpuTime: 2 }] },
    { timestampMs: 1000, processes: [{ id: 1, type: 'browser', cpuTime: 1.1 }, { id: 2, type: 'renderer', cpuTime: 2.5 }] },
    { timestampMs: 2000, processes: [{ id: 1, type: 'browser', cpuTime: 1.2 }, { id: 2, type: 'renderer', cpuTime: 3 }] },
  ];
  const result = summarizeCpuSamples(samples, 4);
  assert.equal(result.chrome.averageCorePercent, 60);
  assert.equal(result.chrome.normalizedAveragePercent, 15);
  assert.equal(result.renderer.averageCorePercent, 50);
  assert.equal(result.browser.averageCorePercent, 10);
});

test('summarizeResources 按资源类型统计', () => {
  const result = summarizeResources([
    { resourceType: 'Script', transferSize: 100, resourceSize: 200, statusCode: 200 },
    { resourceType: 'Image', transferSize: 50, resourceSize: 80, statusCode: 404 },
  ]);
  assert.equal(result.requestCount, 2);
  assert.equal(result.transferBytes, 150);
  assert.equal(result.byType.script.requests, 1);
  assert.equal(result.byType.image.failedRequests, 1);
});

test('sanitizeUrl 移除 userinfo、敏感 fragment 和 api_key', () => {
  const result = sanitizeUrl('https://alice:private@example.com/a?api_key=hidden&page=2#access_token=fragSecret');
  for (const secret of ['alice', 'private', 'hidden', 'fragSecret']) assert.ok(!result.includes(secret));
  assert.ok(result.includes('page=2'));
});

test('原始报告、错误和截图统一脱敏且不修改输入', async () => {
  const { createRedactor } = await import('./lib.mjs');
  const input = {requestedUrl:'http://example.com/?token=sourceSecret', audits:{resource:{details:{items:[{url:'https://example.com/a?api_key=redirectSecret'}]}}, screenshot:{data:'data:image/png;base64,abc'}}, error:'failed sourceSecret at http://example.com/?token=sourceSecret', token:'plainSecret'};
  const output = createRedactor(input.requestedUrl)(input);
  const text = JSON.stringify(output);
  for (const secret of ['sourceSecret', 'redirectSecret', 'plainSecret', 'base64,abc']) assert.ok(!text.includes(secret));
  assert.ok(input.error.includes('sourceSecret'));
});

test('脱敏输入参数值不应改写结构字段名', async () => {
  const { createRedactor } = await import('./lib.mjs');
  const result = createRedactor('https://example.com/?token=cpu')({cpu:{cpuTimeMs:10}, message:'cpu'});
  assert.deepEqual(result.cpu, {cpuTimeMs:10});
  assert.equal(result.message, 'REDACTED');
});
