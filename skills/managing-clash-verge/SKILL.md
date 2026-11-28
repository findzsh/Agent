---
name: managing-clash-verge
description: 在 macOS 上管理 Clash Verge Rev，包括查询状态、切换订阅和代理节点、测速，以及维护已有覆写脚本中的域名分流规则。适用于代理排查和需要临时切换订阅后恢复的自动化任务。
---

# 管理 Clash Verge

使用 `scripts/clash-verge`，不要手工猜测订阅 UID、代理组或 mihomo API。命令输出 JSON；非零退出码表示操作未完成。

## 基本流程

1. 先运行 `scripts/clash-verge status`。
2. 写操作先不带 `--apply` 查看预览。
3. 核对精确名称后，追加 `--apply` 执行。
4. 执行后重新查询状态；配置变更再运行 `scripts/clash-verge verify`。

订阅切换会正常退出并重新启动 Clash Verge。不要并发执行两个切换或在订阅更新期间修改配置。

## 命令

```bash
SKILL="/path/to/agent/skills/managing-clash-verge/scripts/clash-verge"

# 状态和订阅
"$SKILL" status
"$SKILL" profile list
"$SKILL" profile current
"$SKILL" profile switch '目标订阅完整名称'
"$SKILL" profile switch '目标订阅完整名称' --apply

# 代理组和节点
"$SKILL" proxy list
"$SKILL" proxy show '代理组完整名称'
"$SKILL" proxy select '代理组完整名称' '节点完整名称'
"$SKILL" proxy select '代理组完整名称' '节点完整名称' --apply

# 节点或代理组测速
"$SKILL" speed '节点或代理组完整名称'
"$SKILL" speed '节点或代理组完整名称' --url 'https://example.com/generate_204' --timeout 10000

# 域名分流
"$SKILL" route check 'example.com'
"$SKILL" route add 'example.com' direct
"$SKILL" route add 'example.com' proxy --apply
"$SKILL" route add 'ads.example.com' reject --exact --apply
"$SKILL" route remove 'example.com' --apply
"$SKILL" verify
```

`route add ... proxy` 使用脚本中的动态 `${aiProxy}`，切换订阅后会选择该订阅实际存在的 AI 代理组，避免写死 `CroLAX` 导致另一订阅校验失败。默认生成 `DOMAIN-SUFFIX`；仅明确要求精确主机时使用 `--exact`。

## 自动化临时切换

临时切换前记录 `profile current` 返回的原订阅名，目标订阅由用户指定。结束和异常退出时恢复记录的原订阅，核对恢复结果。

```bash
CLASH="/path/to/agent/skills/managing-clash-verge/scripts/clash-verge"
ORIGINAL_PROFILE="<切换前查询到的订阅完整名称>"
TARGET_PROFILE="<用户指定的目标订阅完整名称>"
restore_profile() { "$CLASH" profile switch "$ORIGINAL_PROFILE" --apply; }
trap restore_profile EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
"$CLASH" profile switch "$TARGET_PROFILE" --apply

# 在这里执行自动化主体
```

恢复失败时必须把任务标记为部分完成并报告，不要静默忽略。

## 安全边界

- 不输出或复制 `profiles.yaml` 中的订阅 URL。
- 不直接在线修改 `profiles.yaml.current`；由脚本负责退出、原子写入、重启和回滚。
- 分流只管理 `CODEX-MANAGED-RULES` 标记块，不删除用户手写规则。
- 企业内网 DNS 仅用于对应域名策略，具体地址由用户配置。
- 不全局添加 `respect-rules`、`direct-nameserver` 或 `proxy-server-nameserver`，以免专线节点超时。
- 未找到精确订阅、代理组或节点时停止并列出可选项，不做模糊切换。

## 环境与适用范围

依赖 macOS、Ruby（含 minitest，用于测试）、curl、Node.js 和 Clash Verge Rev。脚本默认使用标准 macOS 配置目录与 `/tmp/verge/verge-mihomo.sock`，可通过 `CLASH_VERGE_HOME`、`CLASH_VERGE_SOCKET` 覆盖。配置验证使用 `/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo`，其他安装位置需适配脚本。

域名分流要求订阅已绑定 JavaScript 覆写，包含 `const domains = [` 插入点，并由已有脚本定义和使用 `${aiProxy}`。该技能不创建这些基础覆写结构。代理组自动选择包含常用名称和兜底逻辑，写入前务必核对预览及执行后的实际出站。

离线测试命令为 `ruby tests/test_clash_verge.rb`，不需要连接真实 Clash。
