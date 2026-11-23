---
name: web-performance-measure
description: 对单个 Web 页面执行标准化、多轮、可复现的性能测量，输出 Lighthouse 核心指标、网络资源、主线程开销及 Chrome/Renderer CPU 占用的 Markdown 与 JSON 报告。**触发场景**："测页面性能 / 测首屏性能 / 跑 Lighthouse / 建性能基线 / 记录优化前后数据 / 看 LCP、CLS、TBT / 看页面 CPU 占用 / 生成性能报告 / web performance measure"。支持分别测多个页面或版本，再把标准报告交给 Agent 比较。**不要用于**：线上 RUM、接口压测、GPU 占用、视觉对比、chunk 源码归因、自动改代码或 CI 门禁。
---
# web-performance-measure

对一个 URL 做多轮 Lighthouse 测量，并在隔离 Chrome 实例中采样 CPU。每次测量独立产出报告；要比较多个版本时，分别运行后把各自的 `summary.json` 或 `report.md` 交给 Agent。

## 依赖

首次使用或 `node_modules` 不存在时：

```bash
SKILL=/path/to/agent/skills/web-performance-measure
bash "$SKILL/setup.sh"
```

需要系统 Node.js 22+ 与 Google Chrome。依赖固定安装在 Skill 自身目录，不改业务项目依赖。

## 默认测量

```bash
node "$SKILL/scripts/measure.mjs" --url 'https://example.com/page'
```

默认行为：

- 桌面端、冷缓存
- 5 个有效样本，失败最多补跑到 10 次
- 每轮使用独立 Chrome 用户目录
- Lighthouse 返回后继续观察 5 秒稳定期 CPU
- 输出 `report.md`、`summary.json`、`environment.json` 和每轮 Lighthouse JSON

常用参数：

```bash
node "$SKILL/scripts/measure.mjs" \
  --url '<页面 URL>' \
  --label '<报告标签>' \
  --runs 5 \
  --profile desktop \
  --cache cold \
  --wait-for '<页面就绪 CSS 选择器>' \
  --settled-ms 5000 \
  --sampling-ms 200 \
  --timeout-ms 60000 \
  --scenario '<业务场景>' \
  --branch '<分支>' \
  --revision '<提交号>' \
  --deployment '<环境>' \
  --note '<说明>' \
  --output '<输出目录>'
```

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--url` | 必填 | 测量地址；报告自动隐藏 token/signature 等敏感 query 值 |
| `--label` | URL 主机名 + 时间 | 报告标签 |
| `--runs` | `5` | 有效样本数，至少 1；严谨结论建议不少于 3 |
| `--profile` | `desktop` | `desktop` 或 `mobile` |
| `--cache` | `cold` | `cold` 或 `warm`；warm 会在同一 Chrome 中先跑一次不计入结果的预热 |
| `--wait-for` | 无 | Lighthouse 完成后额外等待页面出现该 CSS 选择器，再开始稳定期 |
| `--settled-ms` | `5000` | 页面测量完成后的 CPU 观察时间 |
| `--sampling-ms` | `200` | Chrome 进程 CPU 采样间隔，最低 100ms |
| `--timeout-ms` | `60000` | 单轮及就绪选择器超时 |
| `--chrome` | 自动查找 | Chrome 可执行文件路径 |
| `--headed` | 关闭 | 使用有界面 Chrome；默认 headless |

## CPU 口径

CPU 通过 Chrome DevTools Protocol 的进程累计 CPU 时间计算，不依赖 `ps`：

- `loading`：正式 Lighthouse 调用期间。它包含导航、页面加载及 Lighthouse 采集开销，适合版本间同条件比较，不等同于纯页面导航 CPU。
- `settled`：Lighthouse 完成且 `--wait-for` 满足后继续观察的稳定期。
- `averageCorePercent`：100% 代表占满一个逻辑核心，多核并行时可超过 100%。
- `normalizedAveragePercent`：除以逻辑核心数后的整机占比。
- 分别统计全部 Chrome 进程、Renderer 和 Browser；峰值只用于发现瞬时异常，结论优先看平均值、累计 CPU 时间和稳定期持续占用。

两份报告比较 CPU 时，应使用同一台机器、Chrome 主版本、profile、缓存模式、采样间隔和稳定期长度。`summary.json` 的 `comparison.environmentFingerprint` 不一致时，只能把 CPU 差异作为参考。

## 执行门禁

1. 先确认 URL 与目标环境，生产或含真实用户数据的页面需要用户明确授权。
2. 需要登录时，由用户先准备可访问会话；本 Skill 首版不自动登录、不读取浏览器个人 Profile。
3. 测量时不要并行跑构建、测试或其他高 CPU 任务。
4. 有效样本不足 3 份时，可以交付测量结果，但不得给出稳定的性能结论。
5. 失败轮次不会计为 0，也不会进入统计；其他轮次继续，最后统一重试。

## 报告解读

单份报告可以描述当前数据和瓶颈，不能宣称“优化提升了多少”。比较时读取多份 `summary.json`：

1. 先检查 `schemaVersion`、`profileId` 和 `environmentFingerprint`。
2. 比较中位数与 P75，同时给出绝对变化和相对变化。
3. 同时检查有效样本数、失败轮次与 `stability.warnings`。
4. 结合资源体积、主线程审计和 CPU 判断可能原因。
5. 不根据 Lighthouse 总分单独下结论。

需要从异常 chunk 继续追踪源码导入链时，在用户授权后使用项目可用的构建产物分析工具。

## 范围边界

首版不采集 GPU，不保存 HAR/Trace，不自动启动项目，不执行登录，不修改代码，不提供 CI 阻断。多个 URL 只逐个独立测量，每个 URL 保留一套完整报告。
