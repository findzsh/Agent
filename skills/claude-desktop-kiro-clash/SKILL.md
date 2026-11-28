---
name: claude-desktop-kiro-clash
description: 在 macOS 上部署或迁移 Claude Desktop 的 Code、Magpie 和 Kiro 社区插件，并用 Clash Verge Rev 持久代理桌面及模型上游流量。适用于换电脑重装、检查连接命中和排查本地网关。
---

# 配置 Claude Desktop、Magpie、Kiro 与 Clash

目标是在目标 Mac 上用 Claude 桌面的 Code 标签完成实际推理，同时让外部请求持久走 Clash。保留回环直连，分别验证两段外部流量。

| 流量 | 目标 |
|---|---|
| Claude Desktop → Magpie | 本地直连 `127.0.0.1:3425`，端口以本机实际配置为准 |
| Claude Desktop 及其 Code 子进程 → 外部服务 | 由 Clash 捕获，命中真实代理节点 |
| Magpie 及 Bun 插件 → Kiro | 通过 Clash HTTP 或 mixed 端口，命中真实代理节点 |

## 检查目标电脑

- 检查 macOS 架构、Claude Desktop、Kiro IDE、Clash Verge Rev、Magpie 和实际监听端口。检查已有桌面第三方推理配置及 Clash 持久覆写，修改前备份涉及的配置。
- Kiro 官方 FAQ 限制第三方客户端绕过 Kiro 原生接口转发订阅请求。告知用户该插件属于社区接入。用户需要官方支持的路径时，使用 Kiro IDE 或 CLI，或为 Claude Desktop 选择允许网关接入的模型服务。
- 在目标电脑通过 Kiro 完成登录。优先使用插件的现有 IDE 或 CLI 登录选项。迁移时只复制本技能，凭据留在原设备。插件可能刷新并回写本机登录。安装社区插件相当于以当前用户权限执行其代码。

## 安装和连接

1. 从 [Magpie 官方发布](https://github.com/yetone/magpie-releases/releases)安装匹配 arm64 或 amd64 的 macOS 发行版。手动下载时可用 `gh attestation verify <文件> -R yetone/magpie-releases` 核验来源。
2. 运行 `magpie plugin add @magpie-community/opencode-kiro-auth`，再运行 `magpie plugin login kiro`，按选项文字选择复用 Kiro IDE 或 CLI 登录。用 `magpie plugin list` 检查启用、已登录与模型数，汇报时省略账号标识。
3. 运行 `magpie daemon install` 设置登录后常驻，随后执行 `magpie daemon status`。若 `daemon restart` 后显示未加载，执行 `magpie daemon start`。确保入口仅监听回环。
4. 通过 `curl --noproxy '*' -fsS http://127.0.0.1:3425/v1/models` 检查实际网关模型列表。插件有模型但网关没有时，检查服务使用的配置目录和 `magpie accounts discovery` 设置。关闭订阅发现曾导致网关没有模型。开启后也可能发现其他已登录订阅，说明影响，保持已有用户选择，按需限定桌面可见模型。
5. 优先使用隔离桌面入口。依次执行以下命令，最后一条使用实际发现的模型 ID。原版 Claude Desktop 与终端 CLI 有独立配置。桌面的网关设置来自第三方推理配置。

   ```sh
   magpie claude-desktop launcher add
   magpie claude-desktop launcher claude-dir on
   magpie claude-desktop magpie
   magpie visible claude-desktop kiro
   magpie claude-desktop sonnet kiro/claude-sonnet-5.5
   ```

6. 打开 Magpie 命令返回的 **Claude Magpie.app**，切到 **Code**，新建本机会话，在模型菜单选实际的 Kiro 模型。修改网关后完全退出并重开对应实例。终端版也需要接入时，另行用 `ANTHROPIC_BASE_URL` 和本地网关凭据做单次测试。

### 手动打开第三方推理

用上面的 Magpie 命令自动写入桌面配置时，可以直接打开 **Claude Magpie.app**。需要从 Claude Desktop 界面手动设置或检查网关时，按以下路径操作。

1. 在 macOS 顶部菜单栏选择 **Help → Troubleshooting → Enable Developer Mode**（帮助 → 故障排除 → 启用开发者模式）。Claude Desktop 会重启。
2. 重启后选择 **Developer → Configure Third-Party Inference…**（开发者 → 配置第三方推理），选择 **Gateway**。
3. 在 **Gateway base URL** 填写实际本地网关地址，例如 `http://127.0.0.1:3425`，末尾无需加 `/v1`。如界面要求凭据，使用 Magpie 网关凭据。测试连接、保存，再开启新的本地 **Code** 会话验证。
4. 如果表单只读，检查是否有组织下发的配置。管理员配置优先。

## 持久走 Clash

1. 在目标机器上确认 Clash 实际的 HTTP 或 mixed 端口、当前订阅可用的代理组以及组的真实出站节点。启用 Clash 登录启动，使用规则模式并维持 TUN 捕获桌面进程。已有 `managing-clash-verge` 技能时，先用其 `status` 和 `proxy list` 检查。
2. 在 Clash 可持久的规则覆写中，先放 `DOMAIN,localhost,DIRECT`、`IP-CIDR,127.0.0.0/8,DIRECT,no-resolve` 和 `IP-CIDR6,::1/128,DIRECT,no-resolve`。让它们排在进程规则、域名规则和最终匹配规则之前。开启系统代理时也把 `localhost`、`127.0.0.1` 和 `::1` 放入本地绕过列表。
3. 用 Clash 连接面板实测 Claude 的主进程、网络辅助进程和 Code 子进程实际发起的外连。对确认归属的进程优先使用精确 `PROCESS-PATH`，将外连指向目标代理组。进程识别关闭时先启用。进程身份不可用时，根据连接记录给实际目的域加持久规则，并继续检查有无遗漏。用覆写配置保留规则，订阅切换后重新核对组名、规则顺序和节点。
4. 在 Magpie 的 Kiro 提供方或账户代理中保存 `http://127.0.0.1:<本机 HTTP 或 mixed 端口>`。如果当前版本只提供 Magpie 全局代理，先核对其影响范围。重启 daemon，在 Clash 的连接列表确认实际 Kiro 请求命中代理规则和真实节点。显式代理入口可能拿不到原始进程身份，此时为实际观测到的 Kiro 上游域名加持久代理规则。检查登录和推理所用的连接，部分插件请求可能使用独立网络路径，由 TUN 和实际观测补足。终端临时设置的代理环境变量不能作为 launchd 持久化的证据。
5. 这里的持久化指 Clash 正常运行时和重启后的路由。若要求 Clash 停止时也禁止直连，需要另做故障关闭控制，并在停止 Clash 后实测。只有实测拦截成功才可声称有此保证。

## 验证与回退

- 在网关模型列表看到 `kiro/…` 后，对 `/v1/messages` 发送无敏感内容的短请求，检查返回模型与实际回复。
- 在桌面 **Code** 选同一个模型，再发送一次“只回复 OK，不调用工具”。确认真实回复。只有在用户需要时才用空白测试目录验证文件工具调用。
- 对照请求时间检查 Clash 连接面板的进程、目的地址、匹配规则和出站链。桌面模型可用只证明推理成功。重开桌面和 Clash、重启 Magpie 服务后再测，必要时在用户允许的窗口做完整登录重启验证。
- 回退时使用 `magpie claude-desktop default` 还原桌面适配，`magpie claude-desktop launcher remove` 移除独立启动器，`magpie daemon stop` 停止服务。只撤销此次新增的 Clash 覆写和代理设置。若接管前已有配置，按备份和实际差异恢复。

参考资料

- [Magpie 桌面适配](https://usemagpie.ai/docs/zh/claude-desktop) · [Magpie 插件代理](https://usemagpie.ai/docs/plugins) · [回环分流](https://usemagpie.ai/docs/start)
- [Kiro 插件](https://github.com/magpie-community/plugins/tree/main/packages/kiro) · [Kiro FAQ](https://kiro.dev/faq/)
- [Anthropic 桌面网关](https://code.claude.com/docs/en/llm-gateway-connect#desktop-app) · [mihomo 路由规则](https://wiki.metacubex.one/en/config/rules/)
