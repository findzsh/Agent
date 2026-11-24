#!/usr/bin/env node
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import process from 'node:process';
import { pathToFileURL } from 'node:url';
import { launch } from 'chrome-launcher';
import lighthouse from 'lighthouse';
import desktopConfig from 'lighthouse/core/config/desktop-config.js';
import { emulate } from 'lighthouse/core/lib/emulation.js';
import {
  aggregateRuns,
  createRedactor,
  sanitizeText,
  environmentFingerprint,
  extractLighthouseRun,
  renderMarkdown,
  sanitizeUrl,
  summarizeCpuSamples,
} from './lib.mjs';

const HELP = `用法：
  node measure.mjs --url <URL> [参数]

参数：
  --url <URL>             必填，测量页面
  --label <名称>          报告标签
  --runs <数量>           有效轮次，默认 5
  --profile <类型>        desktop|mobile，默认 desktop
  --cache <模式>          cold|warm，默认 cold
  --wait-for <选择器>     Lighthouse 后等待 CSS 选择器
  --settled-ms <毫秒>     稳定期 CPU 观察，默认 5000
  --sampling-ms <毫秒>    CPU 采样间隔，默认 200，最低 100
  --timeout-ms <毫秒>     单轮和选择器超时，默认 60000
  --output <目录>         输出目录
  --chrome <路径>         Chrome 可执行文件
  --scenario <文本>       业务场景
  --branch <文本>         分支
  --revision <文本>       提交号
  --deployment <文本>     环境
  --note <文本>           说明
  --headed                使用有界面 Chrome
  --help                  显示帮助
`;

function parseArgs(argv) {
  const options = {
    runs: 5,
    profile: 'desktop',
    cache: 'cold',
    settledMs: 5000,
    samplingMs: 200,
    timeoutMs: 60000,
    headed: false,
  };
  const names = {
    '--url': 'url',
    '--label': 'label',
    '--runs': 'runs',
    '--profile': 'profile',
    '--cache': 'cache',
    '--wait-for': 'waitFor',
    '--settled-ms': 'settledMs',
    '--sampling-ms': 'samplingMs',
    '--timeout-ms': 'timeoutMs',
    '--output': 'output',
    '--chrome': 'chromePath',
    '--scenario': 'scenario',
    '--branch': 'branch',
    '--revision': 'revision',
    '--deployment': 'deployment',
    '--note': 'note',
  };

  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === '--help') options.help = true;
    else if (arg === '--headed') options.headed = true;
    else if (names[arg]) {
      const value = argv[index + 1];
      if (value == null || value.startsWith('--')) throw new Error(`${arg} 缺少值`);
      options[names[arg]] = value;
      index += 1;
    } else {
      throw new Error(`未知参数：${arg}`);
    }
  }

  for (const key of ['runs', 'settledMs', 'samplingMs', 'timeoutMs']) {
    options[key] = Number(options[key]);
    if (!Number.isInteger(options[key]) || options[key] <= 0) throw new Error(`${key} 必须是正整数`);
  }
  if (options.samplingMs < 100) throw new Error('samplingMs 不能低于 100ms');
  if (!['desktop', 'mobile'].includes(options.profile)) throw new Error('profile 只能是 desktop 或 mobile');
  if (!['cold', 'warm'].includes(options.cache)) throw new Error('cache 只能是 cold 或 warm');
  if (!options.help) {
    if (!options.url) throw new Error('必须提供 --url');
    const url = new URL(options.url);
    if (!['http:', 'https:'].includes(url.protocol)) throw new Error('--url 只支持 http/https');
  }
  return options;
}

function slug(value) {
  return String(value)
    .normalize('NFKC')
    .replace(/[^\p{Letter}\p{Number}._-]+/gu, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 80) || 'page';
}

function timestamp() {
  return new Date().toISOString().replace(/[:.]/g, '-');
}

async function writeJson(file, value, redact = createRedactor()) {
  await fs.writeFile(file, `${JSON.stringify(redact(value), null, 2)}\n`);
}

export class CdpConnection {
  constructor(socket, timeoutMs = 5000) {
    this.socket = socket;
    this.timeoutMs = timeoutMs;
    this.nextId = 1;
    this.pending = new Map();
    this.closed = false;
    socket.addEventListener('message', event => {
      let message;
      try { message = JSON.parse(event.data); } catch { return; }
      const pending = this.pending.get(message.id);
      if (!pending) return;
      this.pending.delete(message.id);
      clearTimeout(pending.timer);
      if (message.error) pending.reject(new Error(message.error.message));
      else pending.resolve(message.result);
    });
    socket.addEventListener('close', () => this.rejectPending());
    socket.addEventListener('error', () => this.close());
  }

  rejectPending() {
    this.closed = true;
    for (const pending of this.pending.values()) {
      clearTimeout(pending.timer);
      pending.reject(new Error('CDP 连接已关闭'));
    }
    this.pending.clear();
  }

  static async connect(url, timeoutMs = 5000) {
    const socket = new WebSocket(url);
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => finish(new Error('CDP 连接超时')), timeoutMs);
      const opened = () => finish();
      const failed = () => finish(new Error('无法连接 CDP'));
      const finish = error => {
        clearTimeout(timer);
        socket.removeEventListener('open', opened);
        socket.removeEventListener('error', failed);
        socket.removeEventListener('close', failed);
        if (error) {
          socket.addEventListener('error', () => {}, { once: true });
          socket.close();
          reject(error);
        } else resolve();
      };
      socket.addEventListener('open', opened, { once: true });
      socket.addEventListener('error', failed, { once: true });
      socket.addEventListener('close', failed, { once: true });
    });
    return new CdpConnection(socket, timeoutMs);
  }

  call(method, params = {}) {
    if (this.closed || this.socket.readyState !== 1) return Promise.reject(new Error('CDP 连接已关闭'));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`CDP 请求超时：${method}`));
      }, this.timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      try { this.socket.send(JSON.stringify({ id, method, params })); }
      catch (error) {
        clearTimeout(timer);
        this.pending.delete(id);
        reject(error);
      }
    });
  }

  close() {
    this.rejectPending();
    this.socket.close();
  }
}

async function fetchJson(url, timeoutMs = 5000) {
  const response = await fetch(url, { signal: AbortSignal.timeout(timeoutMs) });
  if (!response.ok) throw new Error(`${url} 返回 HTTP ${response.status}`);
  return response.json();
}

async function connectBrowser(port) {
  let lastError;
  for (let attempt = 0; attempt < 20; attempt += 1) {
    try {
      const version = await fetchJson(`http://127.0.0.1:${port}/json/version`);
      return { connection: await CdpConnection.connect(version.webSocketDebuggerUrl), version };
    } catch (error) {
      lastError = error;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  }
  throw lastError;
}

export class CpuSampler {
  constructor(connection, intervalMs) {
    this.connection = connection;
    this.intervalMs = intervalMs;
    this.samples = [];
    this.running = false;
    this.timer = null;
    this.inFlight = null;
  }

  async sample() {
    if (this.inFlight) return this.inFlight;
    this.inFlight = this.connection.call('SystemInfo.getProcessInfo')
      .then(({ processInfo }) => {
        this.samples.push({
          timestampMs: Date.now(),
          processes: processInfo.map(({ id, type, cpuTime }) => ({ id, type, cpuTime })),
        });
      })
      .finally(() => { this.inFlight = null; });
    return this.inFlight;
  }

  async start() {
    this.running = true;
    await this.sample();
    const tick = async () => {
      if (!this.running) return;
      try { await this.sample(); } catch { /* 最终由样本数量门禁处理 */ }
      if (this.running) this.timer = setTimeout(tick, this.intervalMs);
    };
    this.timer = setTimeout(tick, this.intervalMs);
  }

  async mark() {
    await this.sample();
    return this.samples.at(-1)?.timestampMs ?? Date.now();
  }

  async stop() {
    if (!this.running) return;
    this.running = false;
    clearTimeout(this.timer);
    try { await this.inFlight; } catch { /* 保留已有样本 */ }
  }
}

export async function openObservedPage(port, url, selector, timeoutMs, settings) {
  // 在 about:blank 上先设置模拟条件，再导航，避免首次请求使用桌面 UA。
  const endpoint = `http://127.0.0.1:${port}/json/new?about:blank`;
  const response = await fetch(endpoint, { method: 'PUT', signal: AbortSignal.timeout(5000) });
  if (!response.ok) throw new Error(`创建稳定期页面失败：HTTP ${response.status}`);
  const target = await response.json();
  const page = await CdpConnection.connect(target.webSocketDebuggerUrl);
  try {
    await page.call('Runtime.enable');
    await page.call('Page.enable');
    await emulate({ sendCommand: (method, params) => page.call(method, params) }, settings);
    const navigation = await page.call('Page.navigate', { url });
    if (navigation.errorText) throw new Error(`稳定期页面导航失败：${navigation.errorText}`);
    const startedAt = Date.now();
    while (Date.now() - startedAt < timeoutMs) {
      const expression = `location.href !== 'about:blank' && document.readyState === 'complete' && ${selector
        ? `Boolean(document.querySelector(${JSON.stringify(selector)}))`
        : 'true'}`;
      try {
        const result = await page.call('Runtime.evaluate', { expression, returnByValue: true });
        if (result.exceptionDetails) throw new Error('稳定期页面选择器无效');
        if (result.result?.value === true) return page;
      } catch (error) {
        if (!error.message.includes('context') && !error.message.includes('Context')) throw error;
      }
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    throw new Error(selector ? `等待选择器超时：${selector}` : '等待稳定期页面加载超时');
  } catch (error) {
    page.close();
    throw error;
  }
}

async function withTimeout(work, timeoutMs) {
  let timer;
  try {
    return await Promise.race([
      work,
      new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('Lighthouse 超时')), timeoutMs); }),
    ]);
  } finally { clearTimeout(timer); }
}

function samplesBetween(samples, startMs, endMs) {
  const before = samples.filter((sample) => sample.timestampMs <= startMs).at(-1);
  const middle = samples.filter((sample) => sample.timestampMs > startMs && sample.timestampMs < endMs);
  const after = samples.find((sample) => sample.timestampMs >= endMs);
  return [before, ...middle, after].filter(Boolean);
}

async function runLighthouse(url, port, options) {
  const flags = {
    port,
    output: 'json',
    logLevel: 'error',
    onlyCategories: ['performance'],
    disableStorageReset: options.cache === 'warm',
  };
  const config = options.profile === 'desktop' ? desktopConfig : undefined;
  const result = await withTimeout(lighthouse(url, flags, config), options.timeoutMs);
  if (!result?.lhr) throw new Error('Lighthouse 未返回报告');
  if (result.lhr.runtimeError) {
    throw new Error(`Lighthouse 运行错误：${result.lhr.runtimeError.code} ${result.lhr.runtimeError.message}`);
  }
  return result.lhr;
}

async function runAttempt(options, attempt, runsDir) {
  const chromeFlags = [
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-component-update',
  ];
  if (!options.headed) chromeFlags.push('--headless=new');

  const chrome = await launch({
    chromePath: options.chromePath,
    chromeFlags,
    logLevel: 'silent',
  });

  let browser;
  let sampler;
  let observedPage;
  try {
    browser = await connectBrowser(chrome.port);
    if (options.cache === 'warm') {
      console.log(`  预热缓存...`);
      await runLighthouse(options.url, chrome.port, options);
    }

    sampler = new CpuSampler(browser.connection, options.samplingMs);
    await sampler.start();
    const loadingStartMs = sampler.samples.at(-1).timestampMs;
    const lhr = await runLighthouse(options.url, chrome.port, options);
    const loadingEndMs = await sampler.mark();

    // Lighthouse 可能关闭审计标签页；稳定期使用同一隔离 Chrome 中的新标签页，
    // 等页面完全就绪后再开始计时，页面导航 CPU 不计入任一阶段。
    observedPage = await openObservedPage(chrome.port, options.url, options.waitFor, options.timeoutMs, lhr.configSettings);
    const settledStartMs = await sampler.mark();
    await new Promise((resolve) => setTimeout(resolve, options.settledMs));
    const settledEndMs = await sampler.mark();
    observedPage.close();
    await sampler.stop();

    const rawFile = `run-${String(attempt).padStart(2, '0')}.json`;
    await writeJson(path.join(runsDir, rawFile), lhr, createRedactor(options.url));
    const logicalCpuCount = os.cpus().length;
    return {
      attempt,
      rawFile: `runs/${rawFile}`,
      lighthouse: extractLighthouseRun(lhr),
      cpu: {
        loading: summarizeCpuSamples(samplesBetween(sampler.samples, loadingStartMs, loadingEndMs), logicalCpuCount),
        settled: summarizeCpuSamples(samplesBetween(sampler.samples, settledStartMs, settledEndMs), logicalCpuCount),
      },
    };
  } finally {
    observedPage?.close();
    browser?.connection.close();
    await sampler?.stop();
    await chrome.kill();
  }
}

function majorVersion(userAgent) {
  return /(?:Chrome|HeadlessChrome)\/(\d+)/.exec(userAgent ?? '')?.[1] ?? null;
}

function consolidateFindings(runs) {
  const byId = new Map();
  for (const run of runs) {
    for (const finding of run.lighthouse.findings) {
      const current = byId.get(finding.id) ?? { ...finding, occurrences: 0 };
      current.occurrences += 1;
      if (finding.score < current.score) Object.assign(current, finding);
      byId.set(finding.id, current);
    }
  }
  return [...byId.values()]
    .toSorted((a, b) => b.occurrences - a.occurrences || a.score - b.score)
    .slice(0, 12);
}

async function main() {
  let options;
  try {
    options = parseArgs(process.argv.slice(2));
  } catch (error) {
    console.error(`参数错误：${sanitizeText(error.message)}\n\n${HELP}`);
    process.exitCode = 2;
    return;
  }
  if (options.help) {
    console.log(HELP);
    return;
  }

  const redact = createRedactor(options.url);
  const startedAt = new Date().toISOString();
  const inferredLabel = `${new URL(options.url).hostname}-${timestamp()}`;
  options.label ??= inferredLabel;
  const outputDir = path.resolve(options.output ?? path.join(process.cwd(), 'web-performance-results', slug(redact(options.label))));
  const runsDir = path.join(outputDir, 'runs');
  const errorsDir = path.join(outputDir, 'errors');
  await fs.mkdir(runsDir, { recursive: true });
  await fs.mkdir(errorsDir, { recursive: true });

  const validRuns = [];
  const failures = [];
  const maxAttempts = options.runs * 2;
  console.log(`测量 ${sanitizeUrl(options.url)}`);
  console.log(`目标 ${options.runs} 个有效样本，输出 ${redact(outputDir)}`);

  for (let attempt = 1; attempt <= maxAttempts && validRuns.length < options.runs; attempt += 1) {
    console.log(`[${attempt}/${maxAttempts}] 开始，已有 ${validRuns.length}/${options.runs} 个有效样本`);
    try {
      const run = await runAttempt(options, attempt, runsDir);
      validRuns.push(run);
      console.log(`  完成：LCP ${Math.round(run.lighthouse.metrics.lcpMs)}ms，Chrome CPU ${run.cpu.loading.chrome?.averageCorePercent ?? '未采集'}%`);
    } catch (error) {
      failures.push({ attempt, timestamp: new Date().toISOString(), message: redact(error.message), stack: redact(error.stack) });
      console.error(`  失败：${redact(error.message)}`);
    }
  }

  await writeJson(path.join(errorsDir, 'failed-runs.json'), failures);
  if (!validRuns.length) {
    console.error(`没有有效样本，错误详情：${redact(path.join(errorsDir, 'failed-runs.json'))}`);
    process.exitCode = 1;
    return;
  }

  const first = validRuns[0].lighthouse;
  const logicalCpuCount = os.cpus().length;
  const chromeMajor = majorVersion(first.userAgent ?? first.environment?.hostUserAgent);
  const profileId = `${options.profile}-${options.cache}-v2`;
  const fingerprintSource = {
    profileId,
    os: `${os.type()} ${os.release()} ${os.arch()}`,
    cpuModel: os.cpus()[0]?.model ?? "unknown",
    totalMemoryBytes: os.totalmem(),
    headed: options.headed,
    chromeMajor,
    lighthouseVersion: first.lighthouseVersion,
    logicalCpuCount,
    samplingIntervalMs: options.samplingMs,
    settledObservationMs: options.settledMs,
    waitFor: options.waitFor ?? null,
  };
  const warnings = [];
  if (validRuns.length < 3) warnings.push('有效样本不足 3 个，不应据此给出稳定的性能结论。');
  if (failures.length) warnings.push(`${failures.length} 次运行失败，比较时需检查失败原因。`);
  if (new Set(validRuns.map((run) => run.lighthouse.finalUrl)).size > 1) warnings.push('不同轮次的最终 URL 不一致。');
  if (validRuns.some((run) => !run.cpu.loading.chrome || !run.cpu.settled.chrome)) warnings.push('部分轮次的 CPU 样本不足。');

  const environment = {
    os: `${os.type()} ${os.release()} ${os.arch()}`,
    cpuModel: os.cpus()[0]?.model ?? 'unknown',
    logicalCpuCount,
    totalMemoryBytes: os.totalmem(),
    chromeVersion: chromeMajor,
    chromeUserAgent: first.userAgent ?? first.environment?.hostUserAgent ?? null,
    lighthouseVersion: first.lighthouseVersion,
    profile: options.profile,
    cache: options.cache,
    headed: options.headed,
    samplingIntervalMs: options.samplingMs,
    settledObservationMs: options.settledMs,
    waitFor: options.waitFor ?? null,
  };
  const summary = {
    schemaVersion: 1,
    measurement: {
      id: path.basename(outputDir),
      label: options.label,
      startedAt,
      completedAt: new Date().toISOString(),
      url: sanitizeUrl(options.url),
      finalUrl: first.finalUrl,
      scenario: options.scenario ?? null,
      branch: options.branch ?? null,
      revision: options.revision ?? null,
      deployment: options.deployment ?? null,
      note: options.note ?? null,
    },
    environment,
    execution: {
      requestedRuns: options.runs,
      validRuns: validRuns.length,
      failedRuns: failures.length,
      attempts: validRuns.length + failures.length,
      maxAttempts,
    },
    comparison: {
      profileId,
      environmentFingerprint: environmentFingerprint(fingerprintSource),
      fingerprintSource,
    },
    aggregate: aggregateRuns(validRuns),
    findings: consolidateFindings(validRuns),
    stability: {
      status: warnings.length ? 'warning' : 'stable',
      warnings,
    },
    runs: validRuns,
    artifacts: {
      report: 'report.md',
      environment: 'environment.json',
      runs: 'runs/',
      failedRuns: 'errors/failed-runs.json',
    },
  };

  await writeJson(path.join(outputDir, 'environment.json'), environment, redact);
  await writeJson(path.join(outputDir, 'summary.json'), summary, redact);
  await fs.writeFile(path.join(outputDir, 'report.md'), renderMarkdown(redact(summary)));
  console.log(`完成：${validRuns.length}/${options.runs} 个有效样本，${failures.length} 次失败`);
  console.log(`报告：${redact(path.join(outputDir, 'report.md'))}`);
  console.log(`数据：${redact(path.join(outputDir, 'summary.json'))}`);
  if (validRuns.length < options.runs) process.exitCode = 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  try { await main(); }
  catch (error) {
    console.error(sanitizeText(error.message));
    process.exitCode = 1;
  }
}
