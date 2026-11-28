# Agent

可供支持 `SKILL.md` 的 Agent 使用。技能自包含，不依赖特定 Agent 的全局配置。原始本地技能保持不变。

| 技能 | 用途 |
| --- | --- |
| [claude-desktop-kiro-clash](skills/claude-desktop-kiro-clash/SKILL.md) | macOS 上配置 Claude Desktop、Magpie、Kiro 与 Clash 持久代理 |
| [managing-clash-verge](skills/managing-clash-verge/SKILL.md) | macOS 上管理 Clash Verge Rev 的订阅、节点、测速与域名分流 |
| [font-subset](skills/font-subset/SKILL.md) | 字体分片、字形校验与浏览器像素比对 |
| [fs-wiki](skills/fs-wiki/SKILL.md) | 飞书知识库文档与多维表格管理 |
| [web-performance-measure](skills/web-performance-measure/SKILL.md) | Lighthouse 多轮测量与 Chrome CPU 报告 |


## 使用

克隆仓库后，将所需的 `skills/<名称>` 复制或链接到 Agent 的技能发现目录；也可直接读取其 `SKILL.md`。文档中的 `/path/to/agent` 替换为本仓库实际绝对路径。无需安装全部技能。

- 字体：Python 3.10+、Node.js 22.19+ / npm 和 Chrome；运行 `bash skills/font-subset/setup.sh`。
- 飞书：Python 3；高级文档读写还需 Node.js/npm，运行 `bash skills/fs-wiki/setup.sh`。按 `.env.example` 在本机配置凭据，不提交真实凭据。没有内置团队节点，目标通过参数或环境变量指定。可选项目分类目录仍兼容 `.repo/repo_config.json`。
- 性能：Node.js 22.19+ 和 Chrome；运行 `bash skills/web-performance-measure/setup.sh`。
- Claude 桌面与 Kiro：macOS、Claude Desktop、Kiro IDE 或 CLI、Clash Verge Rev。按技能说明在目标电脑安装 Magpie、登录 Kiro，并验证桌面推理和 Clash 出站。

浏览器路径与平台有关。Linux 或非默认安装位置通过 `CHROME_PATH` 或 `--chrome` 显式指定。安装脚本使用 Bash，Windows 推荐 WSL；未验证 Windows 原生执行。

依赖在技能目录内安装，运行产物、凭据和缓存不纳入版本控制。各技能保留独立依赖声明与锁文件。

## 本地检查

```bash
python3 -m unittest discover -s skills/fs-wiki/tests -p 'test_*.py'
node --test skills/web-performance-measure/scripts/*.test.mjs
```

安装依赖且本机有 Chrome 后，按顺序执行本地端到端检查：

```bash
skills/font-subset/.venv/bin/python -m unittest discover -s skills/font-subset/tests -p 'test_*.py'
node --test skills/web-performance-measure/scripts/browser.integration.mjs
node --test skills/web-performance-measure/scripts/measure.integration.mjs
```

字体检查会生成最小 TTF/OTF/WOFF/WOFF2 并在中文空格目录内校验。性能检查只访问本地 fixture，验证移动模拟、脱敏和失败退出，不能用来评价页面性能。飞书检查使用模拟接口，不访问真实文档；远端权限、并发编辑和删除任务完成状态需要在获授权的测试空间另行验证。

飞书写前版本复核不是原子锁；追加、整篇覆盖和删除的具体限制见技能说明。性能报告隐藏已知 URL 凭据并省略截图，但仍可能含页面业务内容，分享前检查。

## 安装 Clash Verge 管理技能

```bash
npx skills add findzsh/Agent --skill managing-clash-verge
```

运行依赖和现有覆写脚本要求见该技能的 `SKILL.md`。
