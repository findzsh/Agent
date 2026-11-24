import { createHash } from 'node:crypto';

const SENSITIVE_QUERY_KEYS = /^((?:access|refresh|id)[_-]?token|api[_-]?key|session(?:[_-]?id)?|auth|authorization|code|credential|jwt|key|password|secret|signature|ticket|token)$/i;

export function round(value, digits = 2) {
  if (!Number.isFinite(value)) return null;
  const factor = 10 ** digits;
  return Math.round((value + Number.EPSILON) * factor) / factor;
}

export function percentile(values, ratio) {
  const sorted = values.filter(Number.isFinite).toSorted((a, b) => a - b);
  if (!sorted.length) return null;
  if (sorted.length === 1) return sorted[0];
  const index = (sorted.length - 1) * ratio;
  const lower = Math.floor(index);
  const upper = Math.ceil(index);
  if (lower === upper) return sorted[lower];
  return sorted[lower] + (sorted[upper] - sorted[lower]) * (index - lower);
}

export function aggregateMetric(values, digits = 2) {
  const finite = values.filter(Number.isFinite);
  if (!finite.length) return null;
  return {
    samples: finite.length,
    median: round(percentile(finite, 0.5), digits),
    p75: round(percentile(finite, 0.75), digits),
    min: round(Math.min(...finite), digits),
    max: round(Math.max(...finite), digits),
  };
}

export function sanitizeUrl(value) {
  try {
    const url = new URL(value);
    url.username = "";
    url.password = "";
    for (const key of [...url.searchParams.keys()]) {
      if (SENSITIVE_QUERY_KEYS.test(key)) url.searchParams.set(key, 'REDACTED');
    }
    // fragment 可包含 OAuth 凭据或 SPA 路由中的私密参数，产物中统一隐藏。
    if (url.hash) url.hash = "REDACTED";
    return url.toString();
  } catch {
    return value;
  }
}

export function sanitizeText(value) {
  return String(value).replace(/https?:\/\/[^\s<>"'`]+/g, url => sanitizeUrl(url));
}

export function createRedactor(inputUrl) {
  const secrets = new Set();
  if (inputUrl) {
    const url = new URL(inputUrl);
    for (const [key, value] of url.searchParams) {
      if (SENSITIVE_QUERY_KEYS.test(key) && value) secrets.add(value);
    }
    if (url.username) secrets.add(decodeURIComponent(url.username));
    if (url.password) secrets.add(decodeURIComponent(url.password));
    if (url.hash) {
      const fragment = url.hash.slice(1);
      for (const [key, value] of new URLSearchParams(fragment.replace(/^.*?\?/, ''))) {
        if (SENSITIVE_QUERY_KEYS.test(key) && value) secrets.add(value);
      }
    }
  }
  const variants = [...secrets].flatMap(value => [value, encodeURIComponent(value)])
    .sort((a, b) => b.length - a.length);
  const redact = value => {
    if (typeof value === 'string') {
      if (value.startsWith('data:image/')) return '[截图已省略]';
      let text = sanitizeText(value);
      for (const secret of variants) text = text.split(secret).join('REDACTED');
      return text;
    }
    if (Array.isArray(value)) return value.map(redact);
    if (value && typeof value === 'object') {
      return Object.fromEntries(Object.entries(value).map(([key, item]) => [
        sanitizeText(key), SENSITIVE_QUERY_KEYS.test(key) && typeof item === 'string' ? 'REDACTED' : redact(item),
      ]));
    }
    return value;
  };
  return redact;
}

function processGroup(type) {
  const normalized = String(type || '').toLowerCase();
  if (normalized.includes('renderer')) return 'renderer';
  if (normalized.includes('browser')) return 'browser';
  return 'other';
}

export function summarizeCpuSamples(samples, logicalCpuCount) {
  const ordered = samples.toSorted((a, b) => a.timestampMs - b.timestampMs);
  const intervalPercents = { chrome: [], renderer: [], browser: [], other: [] };
  const cpuSeconds = { chrome: 0, renderer: 0, browser: 0, other: 0 };
  let elapsedSeconds = 0;

  for (let index = 1; index < ordered.length; index += 1) {
    const previous = ordered[index - 1];
    const current = ordered[index];
    const elapsed = (current.timestampMs - previous.timestampMs) / 1000;
    if (!(elapsed > 0)) continue;

    const previousById = new Map(previous.processes.map((item) => [item.id, item]));
    const deltas = { chrome: 0, renderer: 0, browser: 0, other: 0 };
    for (const process of current.processes) {
      const before = previousById.get(process.id);
      if (!before) continue;
      const delta = process.cpuTime - before.cpuTime;
      if (!Number.isFinite(delta) || delta < 0) continue;
      const group = processGroup(process.type);
      deltas.chrome += delta;
      deltas[group] += delta;
    }

    elapsedSeconds += elapsed;
    for (const group of Object.keys(deltas)) {
      cpuSeconds[group] += deltas[group];
      intervalPercents[group].push((deltas[group] / elapsed) * 100);
    }
  }

  const summarizeGroup = (group) => {
    if (!intervalPercents[group].length || elapsedSeconds === 0) return null;
    const averageCorePercent = (cpuSeconds[group] / elapsedSeconds) * 100;
    return {
      averageCorePercent: round(averageCorePercent),
      p75CorePercent: round(percentile(intervalPercents[group], 0.75)),
      peakCorePercent: round(Math.max(...intervalPercents[group])),
      normalizedAveragePercent: round(averageCorePercent / logicalCpuCount),
      cpuTimeMs: round(cpuSeconds[group] * 1000),
    };
  };

  return {
    sampleCount: ordered.length,
    durationMs: round(elapsedSeconds * 1000),
    chrome: summarizeGroup('chrome'),
    renderer: summarizeGroup('renderer'),
    browser: summarizeGroup('browser'),
    other: summarizeGroup('other'),
  };
}

export function summarizeResources(items = []) {
  const result = {
    requestCount: 0,
    transferBytes: 0,
    resourceBytes: 0,
    failedRequests: 0,
    byType: {},
  };

  for (const item of items) {
    const type = String(item.resourceType || item.mimeType?.split('/')[0] || 'other').toLowerCase();
    const transferBytes = Number(item.transferSize) || 0;
    const resourceBytes = Number(item.resourceSize) || 0;
    const failed = Number(item.statusCode) >= 400 || item.failed === true;
    const bucket = result.byType[type] ??= {
      requests: 0,
      transferBytes: 0,
      resourceBytes: 0,
      failedRequests: 0,
    };
    result.requestCount += 1;
    result.transferBytes += transferBytes;
    result.resourceBytes += resourceBytes;
    result.failedRequests += Number(failed);
    bucket.requests += 1;
    bucket.transferBytes += transferBytes;
    bucket.resourceBytes += resourceBytes;
    bucket.failedRequests += Number(failed);
  }

  return result;
}

function auditNumber(lhr, id) {
  const value = lhr.audits?.[id]?.numericValue;
  return Number.isFinite(value) ? value : null;
}

export function extractLighthouseRun(lhr) {
  const networkItems = lhr.audits?.['network-requests']?.details?.items ?? [];
  const mainThreadItems = lhr.audits?.['mainthread-work-breakdown']?.details?.items ?? [];
  const longTasks = lhr.audits?.['long-tasks']?.details?.items ?? [];
  const mainThread = Object.fromEntries(
    mainThreadItems.map((item) => [item.group ?? item.groupLabel ?? 'other', round(Number(item.duration) || 0)]),
  );

  const findings = Object.entries(lhr.audits ?? {})
    .filter(([, audit]) => audit.scoreDisplayMode === 'numeric' && Number.isFinite(audit.score) && audit.score < 0.9)
    .map(([id, audit]) => ({
      id,
      title: audit.title,
      score: audit.score,
      displayValue: audit.displayValue ?? null,
    }))
    .toSorted((a, b) => a.score - b.score)
    .slice(0, 12);

  return {
    requestedUrl: sanitizeUrl(lhr.requestedUrl),
    finalUrl: sanitizeUrl(lhr.finalDisplayedUrl ?? lhr.finalUrl),
    fetchTime: lhr.fetchTime,
    lighthouseVersion: lhr.lighthouseVersion,
    userAgent: lhr.userAgent,
    environment: lhr.environment,
    score: Number.isFinite(lhr.categories?.performance?.score)
      ? round(lhr.categories.performance.score * 100)
      : null,
    metrics: {
      fcpMs: auditNumber(lhr, 'first-contentful-paint'),
      lcpMs: auditNumber(lhr, 'largest-contentful-paint'),
      cls: auditNumber(lhr, 'cumulative-layout-shift'),
      tbtMs: auditNumber(lhr, 'total-blocking-time'),
      speedIndexMs: auditNumber(lhr, 'speed-index'),
      ttiMs: auditNumber(lhr, 'interactive'),
    },
    mainThread: {
      totalMs: auditNumber(lhr, 'mainthread-work-breakdown'),
      breakdown: mainThread,
      longTaskCount: longTasks.length,
      longTaskTotalMs: round(longTasks.reduce((sum, item) => sum + (Number(item.duration) || 0), 0)),
      longestTaskMs: longTasks.length
        ? round(Math.max(...longTasks.map((item) => Number(item.duration) || 0)))
        : 0,
    },
    resources: summarizeResources(networkItems),
    findings,
  };
}

export function aggregateRuns(runs) {
  const metricKeys = ['fcpMs', 'lcpMs', 'cls', 'tbtMs', 'speedIndexMs', 'ttiMs'];
  const metrics = Object.fromEntries(
    metricKeys.map((key) => [key, aggregateMetric(runs.map((run) => run.lighthouse.metrics[key]))]),
  );
  const resourceKeys = ['requestCount', 'transferBytes', 'resourceBytes', 'failedRequests'];
  const resources = Object.fromEntries(
    resourceKeys.map((key) => [key, aggregateMetric(runs.map((run) => run.lighthouse.resources[key]), 0)]),
  );

  const cpuPhase = (phase) => {
    const result = {};
    for (const group of ['chrome', 'renderer', 'browser', 'other']) {
      result[group] = {};
      for (const key of ['averageCorePercent', 'p75CorePercent', 'peakCorePercent', 'normalizedAveragePercent', 'cpuTimeMs']) {
        result[group][key] = aggregateMetric(runs.map((run) => run.cpu[phase]?.[group]?.[key]));
      }
    }
    return result;
  };

  return {
    score: aggregateMetric(runs.map((run) => run.lighthouse.score)),
    metrics,
    resources,
    cpu: {
      loading: cpuPhase('loading'),
      settled: cpuPhase('settled'),
    },
  };
}

export function environmentFingerprint(value) {
  return `sha256:${createHash('sha256').update(JSON.stringify(value)).digest('hex')}`;
}

function formatMetric(value, unit = '') {
  return Number.isFinite(value) ? `${value}${unit}` : '未采集';
}

export function renderMarkdown(summary) {
  const metricRows = [
    ['FCP', summary.aggregate.metrics.fcpMs, 'ms'],
    ['LCP', summary.aggregate.metrics.lcpMs, 'ms'],
    ['CLS', summary.aggregate.metrics.cls, ''],
    ['TBT', summary.aggregate.metrics.tbtMs, 'ms'],
    ['Speed Index', summary.aggregate.metrics.speedIndexMs, 'ms'],
    ['TTI', summary.aggregate.metrics.ttiMs, 'ms'],
  ].map(([name, data, unit]) => `| ${name} | ${formatMetric(data?.median, unit)} | ${formatMetric(data?.p75, unit)} | ${formatMetric(data?.min, unit)} | ${formatMetric(data?.max, unit)} |`).join('\n');

  const cpuRows = ['chrome', 'renderer', 'browser'].map((group) => {
    const loading = summary.aggregate.cpu.loading[group];
    const settled = summary.aggregate.cpu.settled[group];
    return `| ${group} | ${formatMetric(loading.averageCorePercent?.median, '%')} | ${formatMetric(loading.peakCorePercent?.median, '%')} | ${formatMetric(settled.averageCorePercent?.median, '%')} | ${formatMetric(settled.peakCorePercent?.median, '%')} |`;
  }).join('\n');

  const warnings = summary.stability.warnings.length
    ? summary.stability.warnings.map((item) => `- ${item}`).join('\n')
    : '- 无';
  const findings = summary.findings.length
    ? summary.findings.map((item) => `- **${item.title}**：${item.displayValue ?? `得分 ${item.score}`}`).join('\n')
    : '- 未发现 Lighthouse 低于 90 分的数值审计项。';

  return `# Web Performance Measurement

## 测量对象

- 标签：${summary.measurement.label}
- URL：${summary.measurement.url}
- 最终 URL：${summary.measurement.finalUrl ?? '未获得'}
- 场景：${summary.measurement.scenario ?? '未填写'}
- 分支 / 版本：${summary.measurement.branch ?? '未填写'} / ${summary.measurement.revision ?? '未填写'}
- 开始时间：${summary.measurement.startedAt}

## 测量环境

- Profile：${summary.environment.profile}
- 缓存：${summary.environment.cache}
- Chrome：${summary.environment.chromeVersion ?? '未获得'}
- Lighthouse：${summary.environment.lighthouseVersion ?? '未获得'}
- CPU：${summary.environment.cpuModel}（${summary.environment.logicalCpuCount} 个逻辑核心）
- CPU 采样间隔：${summary.environment.samplingIntervalMs}ms
- 稳定期：${summary.environment.settledObservationMs}ms
- 可比性指纹：\`${summary.comparison.environmentFingerprint}\`

## 执行情况

- 计划有效样本：${summary.execution.requestedRuns}
- 实际有效样本：${summary.execution.validRuns}
- 失败轮次：${summary.execution.failedRuns}
- 总尝试次数：${summary.execution.attempts}

## 核心指标

| 指标 | 中位数 | P75 | 最小值 | 最大值 |
| --- | ---: | ---: | ---: | ---: |
${metricRows}

## CPU 占用

> CPU 的 100% 表示占满一个逻辑核心。loading 是 Lighthouse 正式采集窗口，包含采集开销；settled 是新标签页重新导航后的稳定观察窗口，沿用该轮设备模拟；第二次导航的缓存与存储状态可能不同。

| 进程组 | loading 平均值中位数 | loading 峰值中位数 | settled 平均值中位数 | settled 峰值中位数 |
| --- | ---: | ---: | ---: | ---: |
${cpuRows}

## 网络资源

| 指标 | 中位数 | P75 | 最小值 | 最大值 |
| --- | ---: | ---: | ---: | ---: |
| 请求数 | ${formatMetric(summary.aggregate.resources.requestCount?.median)} | ${formatMetric(summary.aggregate.resources.requestCount?.p75)} | ${formatMetric(summary.aggregate.resources.requestCount?.min)} | ${formatMetric(summary.aggregate.resources.requestCount?.max)} |
| 传输字节 | ${formatMetric(summary.aggregate.resources.transferBytes?.median)} | ${formatMetric(summary.aggregate.resources.transferBytes?.p75)} | ${formatMetric(summary.aggregate.resources.transferBytes?.min)} | ${formatMetric(summary.aggregate.resources.transferBytes?.max)} |
| 失败请求 | ${formatMetric(summary.aggregate.resources.failedRequests?.median)} | ${formatMetric(summary.aggregate.resources.failedRequests?.p75)} | ${formatMetric(summary.aggregate.resources.failedRequests?.min)} | ${formatMetric(summary.aggregate.resources.failedRequests?.max)} |

## Lighthouse 主要发现

${findings}

## 稳定性与限制

${warnings}

单份报告只描述当前数据，不证明某次优化带来的变化。比较多个版本时，应先确认 profile 与环境指纹一致，再比较中位数和 P75。

## 原始证据

- 结构化汇总：\`summary.json\`
- 环境：\`environment.json\`
- 每轮 Lighthouse 原始结果：\`runs/\`
- 失败详情：\`errors/failed-runs.json\`
`;
}
