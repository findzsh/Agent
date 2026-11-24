---
name: fs-wiki
description: 飞书知识库节点的增删改查工具,覆盖 docx 文档和 bitable 多维表格。**触发场景**:"把 xxx 写到飞书知识库 / 归档到 wiki / 落到知识库 / 推到 wiki / 在 wiki 里建一张多维表格 / 起一张 bitable / 起跟踪表 / 读一下那篇 wiki 文档 / 删掉那篇 wiki / 查里程碑表里有哪些行 / 按 record_id 删行"。子命令:建/读/删 docx、建或更新 bitable (含 --replace 清空)、列 bitable 记录、删行。**不要用于**:发飞书 IM 消息 / 改飞书项目 story 或 issue 状态。
---

# fs-wiki

管理飞书知识库节点。 Two object types: **docx** (markdown documents) and **bitable** (multi-dimensional tables). Standalone: everything it needs lives in this directory.

入口与 Agent 无关。将 SKILL 设置为本技能安装目录的绝对路径：

```bash
SKILL=/path/to/agent/skills/fs-wiki
python3 "$SKILL/wiki.py" <subcommand> ...
```

## When to use

- User wants markdown archived to the team wiki → `create-or-update-doc`
- User wants a tracking/milestone table in wiki → `create-or-update-bitable`
- Need to know whether a row already exists before inserting → `list-bitable-rows` / `upsert-bitable-row`
- User wants to read a wiki page → `get-doc`

Do NOT use for sending messages. This skill locates docs by title under a parent node, or by `--node-token` (wiki URL or token).

## Subcommands

按标题定位时传 `--parent <wiki_url_or_node_token>`，或设置 `FS_WIKI_DEFAULT_PARENT`。所有子命令都支持在子命令前或后传 `--parent`；两处同时提供时以后者为准。使用 `--node-token` 定位已有节点时不需要父节点。标题按原样保留；`--no-ai-prefix` 仅作为兼容参数。

### create-or-update-doc

Create a new docx, or update the sibling with the same title. Node token preserved on update so links keep working.

On update it edits at the smallest granularity: each top-level block (heading, paragraph, quote, code, table, one top-level list item with its sub-items) is compared and only changed blocks are replaced / inserted / deleted; for a table whose row/column count is unchanged, only the changed cells are rewritten, so the table keeps its hand-tuned column widths. Adding/removing table rows or columns rewrites that one table (its widths reset; other tables untouched). If blocks cannot be aligned it falls back to section-level, and only then to the stop rule below. stderr shows `按块更新：N 处改动` (or `按章节更新`). If the remote structure cannot be aligned, it **stops without writing** (exit non-zero) — do not work around it by calling wiki.py internals or lark-cli `overwrite`; tell the user, and only after they agree rerun with `--allow-overwrite` (loses hand-tuned widths / comments) or use `--mode append`. 块更新和显式整篇覆盖都会在写前复核版本，发现版本变化或无法取得版本时停止写入。这是客户端检查，不是服务端原子锁：复核后到写入之间，以及多次块操作之间，仍存在并发窗口；多人同时编辑时应协调写入。 If one edit fails midway, it reports how many planned edits were already applied — `get-doc` and merge before retrying. Local wins: if someone edited a block's text on Feishu and your local block differs, that block is replaced — `get-doc` first and merge.

```bash
python3 "$SKILL/wiki.py" create-or-update-doc \
  --title "项目 X 开发说明" --content-file ./docs/x.md
# or inline: --content "# 概述..."
```

**Write into a specific existing doc** (user gives a target wiki URL, e.g. "把总结放到 <链接> 里"): use `--node-token`. It never creates a child page and never changes the title. Do not call wiki.py internals for this.

```bash
# 让目标文档内容与本地一致（只改有变化的章节；目标是空文档时等于写入全文）
python3 "$SKILL/wiki.py" create-or-update-doc \
  --node-token "<wiki_url_or_token>" --content-file ./summary.md
# 目标已有内容、只想加在文末
python3 "$SKILL/wiki.py" create-or-update-doc \
  --node-token "<wiki_url_or_token>" --mode append --content-file ./summary.md
```

`--mode append` 同样支持按标题定位：只追加正文，不修改已有块；需要 lark-cli，缺失时直接报错，不降级覆盖。重复追加并不幂等，网络失败后先读取远端再决定是否重试。

Default `--mode patch` makes the doc match your content block by block (deleting remote blocks that are not in your content) — if the target already has content the user wants to keep, use `--mode append` (or `get-doc` first and merge).

**Maintaining an existing doc**: full writes are only for empty docs. For every later change: `get-doc` the latest version first, merge any remote edits into your local copy, then `create-or-update-doc` — it only touches the blocks / cells you changed.

Typical "summarize doc A into doc B": `get-doc --node-token <A>` → write the summary to a local `.md` → `get-doc --node-token <B>` to see whether B is empty → `create-or-update-doc --node-token <B>` (empty) or `--mode append` (non-empty) → `get-doc` B again to verify.

`--doc-class requirement|design|project|develop|test --story-id <id> [--story-folder "<title>[<id>]"]` places the doc under `<wiki-root>/<分类>/...`, reading `wiki.project_wiki_node_token` / `wiki.<class>_root_node` from the current workspace's `.repo/repo_config.json` (`.repo/repo_config.local.json` overrides). Without that config it errors instead of guessing.

Markdown support: headings, paragraphs, bullet / ordered / nested lists, GFM tables, `> quote`, fenced code, divider, **bold**, *italic*, `inline code`, `[text](url)`, `==red text==`. Relative links render as `text (path)`; images render as the text `[图片: url]`. Never put a literal `|` inside a table cell (write `、` or `/`).

### get-doc

读取 docx 的 Markdown。表格、嵌套列表及受支持的行内样式会保留；红色文本通过同版本 XML 辅助恢复为 `==文本==`。重复文本导致样式无法唯一定位时发出有损读取警告并设置 `lossy=true`，不要将这种副本直接用于覆盖同步。 `--with-meta` prints JSON `{content, revision_id, lossy}`; `--out-file` writes to a file.

```bash
python3 "$SKILL/wiki.py" get-doc --title "项目 X 开发说明"
python3 "$SKILL/wiki.py" get-doc --node-token <token_or_wiki_url>
```

### delete-doc

```bash
python3 "$SKILL/wiki.py" delete-doc --parent <parent_wiki_url> --title "..." --yes
# 或定位明确的已有 docx 节点
python3 "$SKILL/wiki.py" delete-doc --node-token <wiki_url_or_token> --yes
```

删除不可逆，执行前必须取得用户对具体目标的确认。命令要求 `--yes`，通过官方 lark-cli 删除 wiki 节点，并显式设置 `--include-children=false` 保留子节点、提升到父级。缺少 CLI 时停止。输出 `deletion_requested` 和 CLI 返回值；若有异步任务，检查任务状态后才能宣称删除完成。本仓库测试不执行真实远端删除。

### move-doc

```bash
python3 "$SKILL/wiki.py" move-doc --node-token <token_or_url> --target-parent <token_or_url>
```

### create-or-update-bitable

```bash
python3 "$SKILL/wiki.py" create-or-update-bitable \
  --title "迭代任务跟踪" --schema schema.json --rows rows.json [--replace]
```

`--schema` / `--rows` accept a file path or a JSON literal. `schema.json` is `[{"name": ..., "type": text|number|single_select|multi_select|date|checkbox|person|url|attachment, "property"?: {...}}, ...]`. Date values are millisecond timestamps; person values are `[{"id": "ou_xxx"}]`; url/attachment values are `{"link": "...", "text": "..."}`.

Title match → reuse bitable, add missing fields, append rows (no field deletion). Title miss → new bitable. `--replace` wipes records before insert.

### list-bitable-rows

```bash
python3 "$SKILL/wiki.py" list-bitable-rows --title "里程碑"
```

Returns `[{record_id, fields}, ...]`.

### upsert-bitable-row

Match one row by `--match-field` and update it in place; insert if absent.

```bash
python3 "$SKILL/wiki.py" upsert-bitable-row --node-token <bitable_wiki_url_or_node_token> \
  --match-field 需求ID --fields fields.json
```

### delete-bitable-rows

```bash
python3 "$SKILL/wiki.py" delete-bitable-rows --title "..." --record-ids rec_xxx,rec_yyy
```

Destructive: confirm with the user before running.

## lark-cli (docx body)

`get-doc` / `create-or-update-doc` call the official lark-cli as the app bot. It is installed into `vendor/lark-cli` by `bash "$SKILL/setup.sh"` (or `python3 larkcli.py install`); the version is pinned in `larkcli.py`. It never touches `~/.lark-cli` or the keychain. If lark-cli is missing (or `FS_WIKI_LARK_CLI=off`), fs-wiki falls back to the old implementation: reads drop tables / nested lists; updating a non-empty doc would wipe and rewrite it, so it stops unless `--allow-overwrite` is given. A single table with more than ~250 rows exceeds Feishu's 1000-block-per-write limit in this path and is rejected with a clear error.

## Credentials

`LARK_APP_ID` / `LARK_APP_SECRET` 优先读取环境变量；未提供的项从 `FS_WIKI_ENV` 指定文件读取，未指定文件时读取技能目录的 `.env`。参考 `.env.example`，本地凭据文件使用 `chmod 600`，不要输出或提交。安装脚本不要求必须有 `.env`，依赖安装失败会返回非零状态。

## Common errors

- `230013 Bot has NO availability ...` — bot scope doesn't cover wiki space members.
- `131006 permission denied` / `1770032 forbidden` — add the app bot as a collaborator (with edit permission) on the target wiki node.
- `1254xxx` — wiki permissions, needs `wiki:node:create` + `wiki:node:retrieve`.
- `99991xxx` — bad app credentials.
- `99991672` (bitable `--replace` only) — missing bitable read permission.

## Self-check

```bash
cd "$SKILL" && python3 -m unittest discover -s tests -p "test_*.py"
```

可选 `FEISHU_WIKI_WEB_BASE=https://your-tenant.feishu.cn/wiki/` 用于输出本租户的网页链接；未配置时输出通用飞书链接，访问可能需要租户域名。

列表比较保留相对嵌套深度，兼容两空格和四空格的导出写法；红色样式参与比较，无法从 XML 安全恢复时拒绝自动 patch，不会默认为“没有改动”。其他复杂富文本格式仍受 CLI 导出能力限制。
