#!/usr/bin/env python3
"""fs-wiki: CRUD on Feishu wiki docx + bitable nodes.

Subcommands:
  create-or-update-doc        markdown -> docx (wipe+rewrite on title match).
                              Pass --doc-class + --story-id to enable the
                              three-tier resolver: <wiki-root>/<category>/
                              <story-id>/<title> (mirrors the local 4-class
                              workspace layout); category subnode auto-created
                              when wiki.<class>_root_node is unset.
  get-doc                     read existing docx as markdown. --out-file writes to
                              a file; --with-meta outputs JSON {content,
                              revision_id, lossy}.

docx 正文读写优先走 lark-cli（见 larkcli.py / md_compat.py）：读取保留表格、
嵌套列表与行内样式；更新已有文档时只替换有变化的章节。lark-cli 不可用时
退回下方的旧实现（整篇清空重写、读取有损）。
  delete-doc                  remove a docx wiki node
  create-or-update-bitable    bitable schema + rows (append; --replace to wipe)
  list-bitable-rows           dump every record as JSON
  delete-bitable-rows         delete rows by record_id
  upsert-bitable-row          match an existing row by a key field and PUT
                              update it; fall back to insert if no match.
                              (T6 milestone five-state model)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path

_HERE = Path(__file__).resolve()
# 独立 skill：依赖全部在同目录，被 importlib 按文件路径加载时也要能找到
if str(_HERE.parent) not in sys.path:
    sys.path.insert(0, str(_HERE.parent))

from lark_open import http, tenant_access_token, wiki_url, cred_get  # noqa: E402,F401
import larkcli  # noqa: E402
import md_compat  # noqa: E402

DEFAULT_SPACE_ID = None
# 可选默认父节点由使用者配置，不内置任何租户目标
DEFAULT_PARENT_NODE_TOKEN = cred_get("FS_WIKI_DEFAULT_PARENT", "")


# ---- common helpers --------------------------------------------------------

def parse_parent(raw):
    raw = raw or DEFAULT_PARENT_NODE_TOKEN
    if not raw:
        sys.exit("[fs-wiki] 请传 --parent <wiki-url-or-token> 或配置 FS_WIKI_DEFAULT_PARENT")
    m = re.search(r"/wiki/([A-Za-z0-9]+)", raw)
    node_token = m.group(1) if m else raw
    return None, node_token


def resolve_node(token, node_token):
    r = http("GET", "/open-apis/wiki/v2/spaces/get_node", token=token, query={"token": node_token})
    if r.get("code") != 0:
        sys.exit(f"get_node error: {r}")
    return r["data"]["node"]


def list_children(token, space_id, parent_node_token):
    children, page_token = [], None
    while True:
        q = {"parent_node_token": parent_node_token, "page_size": 50}
        if page_token:
            q["page_token"] = page_token
        r = http("GET", f"/open-apis/wiki/v2/spaces/{space_id}/nodes", token=token, query=q)
        if r.get("code") != 0:
            sys.exit(f"list_children error: {r}")
        # 飞书在空结果时偶尔返回 data=null 或 items=null (而非 [], 跟文档不一致),
        # 用 `or` 兜底; .get(k, default) 在 value=None 时不走 default。
        data = r.get("data") or {}
        children.extend(data.get("items") or [])
        if not data.get("has_more"):
            break
        page_token = data.get("page_token")
    return children


def find_sibling_by_title(token, space_id, parent_node_token, title):
    for n in list_children(token, space_id, parent_node_token):
        if n.get("title") == title:
            return n
    return None


def create_wiki_node(token, space_id, parent_node_token, title, obj_type="docx"):
    r = http("POST",
             f"/open-apis/wiki/v2/spaces/{space_id}/nodes",
             token=token,
             body={"obj_type": obj_type, "parent_node_token": parent_node_token,
                   "node_type": "origin", "title": title})
    if r.get("code") != 0:
        sys.exit(f"create wiki node error: {r}")
    return r["data"]["node"]


def ensure_subnode(token, space_id, parent_node_token, title, obj_type="docx"):
    """Find sibling by title under parent; create as obj_type if missing.

    Idempotent. Returns the node dict.
    """
    sibling = find_sibling_by_title(token, space_id, parent_node_token, title)
    if sibling:
        return sibling
    return create_wiki_node(token, space_id, parent_node_token, title, obj_type)


def resolve_doc_class_parent(token, doc_class, story_id, fallback_parent_arg,
                             story_folder=None):
    """Wiki parent resolver — `design/test` 类多挂一层聚合节点, 其他类直挂.

    设计 (D45 修订, 2026-05-17):
      - requirement / project / develop: 单文档, 直接落 <category>/<title>[<id>]
        (沿用 U8 简化, 一份 story 一份文档)
      - design: 多份设计资产 (figma-spec / figma-draft / ui-review-report),
        必须套 <title>[<id>]/ 子目录
      - test: 多份文档 (需求分析 / 需求检查 / 测试用例 / fs-issues / 缺陷分析报告),
        必须套 <title>[<id>]/ 子目录, 否则 4-5 份平铺在 test/ 下找不到对应 story

    Args:
        token: tenant access token
        doc_class: one of DOC_CLASSES (requirement|design|project|develop|test)
        story_id: numeric story id (备用, story_folder 没传时退化用)
        fallback_parent_arg: --parent 原值 (workspace_defaults 没配时退化用)
        story_folder: <title>[<id>] 字面值 (design/test 类必传, 用作子目录节点标题)

    Returns (space_id, parent_node_token) — design/test 类是
    <category>/<title>[<id>]/ 节点,其他类是 <category>/ 节点.

    Layout produced:

        <root>/
          requirement/
            <title>[<id>]                    ← docx 直接挂这里
          design/
            <title>[<id>]/                   ← 设计类聚合中间节点
              figma-spec                     ← 设计输入说明
          test/
            <title>[<id>]/                   ← D45: test 类聚合中间节点
              需求分析[<id>]                  ← 子文档 1
              需求检查[<id>]                  ← 子文档 2
              ...
    """
    from lark_open import resolve_wiki_parent
    info = resolve_wiki_parent(doc_class)

    # P0 防误伤 (D45 修订): source=default 时直接报错, 不再静默 fallback 到
    # 未配置的默认根。否则用户 cwd 不在 workspace 时, find_sibling_by_title
    # 会在工具架构根下找到同名脏数据节点 (比如历史误挂的 'U5首页配置1.0[xxx]')
    # 把内容 update 进去, 数据完全跑偏。
    if info["source"] == "default":
        sys.exit(
            f"[fs-wiki] resolver source=default — "
            f"无法定位 doc-class {doc_class!r} 的 wiki 父节点。\n"
            f"原因: 当前 cwd 拿不到 workspace 配置, 或 .repo/repo_config.json[wiki."
            f"project_wiki_node_token] 为空。\n"
            f"修法 (任选其一):\n"
            f"  1. cd 到 workspace 目录里再跑 (有效的 workspace 含 .repo/repo_config.json)\n"
            f"  2. 在 .repo/repo_config.json (或 .local.json) 的 wiki 段填 "
            f"project_wiki_node_token 或 {doc_class}_root_node\n"
            f"  3. 显式传 --parent <wiki-url>, 但不要用 --doc-class (退化到老路径)"
        )

    # Pick the starting parent based on resolver decision
    parent_token = info["node_token"]
    parent = resolve_node(token, parent_token)
    space_id = parent["space_id"]

    # If we only have a workspace root, materialize the category subnode
    if info["source"] == "root":
        cat = ensure_subnode(token, space_id, parent_token,
                             info["category_label"], obj_type="docx")
        parent_token = cat["node_token"]
        space_id = cat["space_id"]

    # D45: test 类多份文档, 套 <title>[<id>]/ 中间节点; D53: design 同理.
    if doc_class in ("design", "test"):
        folder_title = (story_folder or "").strip()
        if not folder_title:
            # 兜底: 没传 story_folder 用 story_id 当目录名 (跟老版本一致, 但跨剧本不稳)
            folder_title = str(story_id) if story_id else ""
        if folder_title:
            sub = ensure_subnode(token, space_id, parent_token,
                                 folder_title, obj_type="docx")
            parent_token = sub["node_token"]
            space_id = sub["space_id"]

    return space_id, parent_token


def resolve_target(token, args, want_obj_type=None):
    """Resolve target wiki node from args. Returns the node dict, or None if not found."""
    if getattr(args, "node_token", None):
        # F4 修复: --node-token 接受完整 wiki URL (含 querystring), 自动提取 token
        # 用 parse_parent 复用同一套正则 (匹配 /wiki/<token>)
        _, real_token = parse_parent(args.node_token)
        node = resolve_node(token, real_token)
        if want_obj_type and node.get("obj_type") != want_obj_type:
            sys.exit(f"node is {node.get('obj_type')}, not {want_obj_type}")
        return node
    space_id, parent_node_token = parse_parent(args.parent)
    parent = resolve_node(token, parent_node_token)
    space_id = parent["space_id"]
    sibling = find_sibling_by_title(token, space_id, parent_node_token, args.title)
    if sibling and want_obj_type and sibling.get("obj_type") != want_obj_type:
        sys.exit(f"node {args.title!r} exists but is {sibling.get('obj_type')}, not {want_obj_type}")
    return sibling


# ---- docx blocks ----------------------------------------------------------

def get_doc_blocks(token, document_id):
    blocks, page_token = [], None
    while True:
        q = {"page_size": 500, "document_revision_id": -1}
        if page_token:
            q["page_token"] = page_token
        r = http("GET", f"/open-apis/docx/v1/documents/{document_id}/blocks", token=token, query=q)
        if r.get("code") != 0:
            sys.exit(f"list blocks error: {r}")
        data = r.get("data") or {}
        blocks.extend(data.get("items") or [])
        if not data.get("has_more"):
            break
        page_token = data.get("page_token")
    return blocks


DESCENDANT_LIMIT = 1000  # descendant 接口单次上限（99992402）


def batch_descendants(descendants):
    """按顶层块连同子树分批，每批不超过 DESCENDANT_LIMIT；单个顶层块超限时报错。"""
    by_id = {b["block_id"]: b for b in descendants}
    referenced = {c for b in descendants for c in (b.get("children") or [])}

    def subtree(bid, acc):
        b = by_id.get(bid)
        if b:
            acc.append(b)
            for c in b.get("children") or []:
                subtree(c, acc)
        return acc

    batches, current = [], []
    for top in (b for b in descendants if b["block_id"] not in referenced):
        group = subtree(top["block_id"], [])
        if len(group) > DESCENDANT_LIMIT:
            raise ValueError(f"单个块包含 {len(group)} 个子块，超过飞书单次写入上限 {DESCENDANT_LIMIT}"
                             "（通常是行数过多的表格），请拆成多张表")
        if current and len(current) + len(group) > DESCENDANT_LIMIT:
            batches.append(current)
            current = []
        current.extend(group)
    if current:
        batches.append(current)
    return batches


def append_blocks_batched(token, document_id, parent_block_id, descendants):
    try:
        batches = batch_descendants(descendants)
    except ValueError as e:
        sys.exit(f"[fs-wiki] {e}")
    for batch in batches:
        append_blocks(token, document_id, parent_block_id, batch, index=-1)


def append_blocks(token, document_id, parent_block_id, descendants, index=0):
    referenced = set()
    for b in descendants:
        for cid in (b.get("children") or []):
            referenced.add(cid)
    top_level = [b["block_id"] for b in descendants
                 if b.get("block_id") and b["block_id"] not in referenced]
    r = http("POST",
             f"/open-apis/docx/v1/documents/{document_id}/blocks/{parent_block_id}/descendant",
             token=token,
             body={"index": index,
                   "children_id": top_level,
                   "descendants": descendants})
    if r.get("code") != 0:
        sys.exit(f"descendant.create error: {r}")
    return r["data"]


# ---- markdown -> docx blocks ---------------------------------------------

def _is_absolute_url(href: str) -> bool:
    """True if href has an http(s):// or ftp:// scheme. Feishu wiki rejects
    link.url without a scheme (1770006); fall back to inline-code rendering
    for non-URL refs."""
    if not href:
        return False
    h = href.strip().lower()
    return h.startswith(("http://", "https://", "ftp://", "mailto:"))


def _encode_href(href: str) -> str:
    """Percent-encode chars Feishu wiki rejects in link URLs.

    Feishu wiki's descendant.create rejects link.url containing literal spaces
    or non-ASCII bytes (returns 1770006 schema mismatch). Already-encoded URLs
    pass through unchanged because `safe` keeps `%` plus all RFC 3986 reserved
    chars.
    """
    if not href:
        return href
    return urllib.parse.quote(
        href, safe=":/?#[]@!$&'()*+,;=%"
    )


def _text_run(text, bold=False, italic=False, inline_code=False, link=None, text_color=None):
    style = {}
    if bold: style["bold"] = True
    if italic: style["italic"] = True
    if inline_code: style["inline_code"] = True
    if text_color: style["text_color"] = text_color  # FontColor 枚举 1-7, 1=红
    el = {"text_run": {"content": text, "text_element_style": style}}
    if link:
        # Feishu wiki only accepts absolute URLs; render relative refs as plain
        # text with the (path) inline so the link target is still visible.
        if _is_absolute_url(link):
            el["text_run"]["text_element_style"]["link"] = {"url": _encode_href(link)}
        else:
            el["text_run"]["content"] = f"{text} ({link})"
    return el


def _parse_inline(text):
    elements = []
    i, n = 0, len(text)
    buf = ""
    def flush():
        nonlocal buf
        if buf:
            elements.append(_text_run(buf))
            buf = ""
    while i < n:
        ch = text[i]
        if ch == "!" and i + 1 < n and text[i+1] == "[":
            m = re.match(r"!\[([^\]]*)\]\(([^)]+)\)", text[i:])
            if m:
                buf += f"{INLINE_IMAGE_PREFIX}{m.group(2)}]"
                i += m.end()
                continue
        if ch == "[":
            m = re.match(r"\[([^\]]+)\]\(([^)]+)\)", text[i:])
            if m:
                flush()
                elements.append(_text_run(m.group(1), link=m.group(2)))
                i += m.end()
                continue
        if text.startswith("==", i):
            end = text.find("==", i + 2)
            if end != -1:
                flush()
                # ==text== → 标红 (FontColor 1). 内部再支持 **加粗** 组合
                inner = text[i+2:end]
                bold_inner = inner.startswith("**") and inner.endswith("**") and len(inner) > 4
                content = inner[2:-2] if bold_inner else inner
                elements.append(_text_run(content, bold=bold_inner, text_color=1))
                i = end + 2
                continue
        if text.startswith("**", i):
            end = text.find("**", i + 2)
            if end != -1:
                flush()
                elements.append(_text_run(text[i+2:end], bold=True))
                i = end + 2
                continue
        if ch == "*" and not text.startswith("**", i):
            end = text.find("*", i + 1)
            if end != -1:
                flush()
                elements.append(_text_run(text[i+1:end], italic=True))
                i = end + 1
                continue
        if ch == "`":
            end = text.find("`", i + 1)
            if end != -1:
                flush()
                elements.append(_text_run(text[i+1:end], inline_code=True))
                i = end + 1
                continue
        buf += ch
        i += 1
    flush()
    return elements or [_text_run("")]


BTYPE_TEXT = 2
BTYPE_HEADING = {1:3, 2:4, 3:5, 4:6, 5:7, 6:8}
BTYPE_BULLET = 12
BTYPE_ORDERED = 13
BTYPE_CODE = 14
BTYPE_QUOTE = 15
BTYPE_DIVIDER = 22
BTYPE_IMAGE = 27
BTYPE_TABLE = 31
BTYPE_TABLE_CELL = 32

MAX_NEST_DEPTH = 5
INLINE_IMAGE_PREFIX = "[图片: "
_INLINE_IMAGE_PREFIX = INLINE_IMAGE_PREFIX

LANG_MAP = {
    "": 1, "plain": 1, "text": 1,
    "python": 49, "py": 49,
    "javascript": 30, "js": 30, "typescript": 63, "ts": 63,
    "json": 31, "yaml": 65, "yml": 65,
    "bash": 28, "shell": 28, "sh": 28, "zsh": 28,
    "go": 22, "java": 29, "rust": 55, "sql": 56,
    "html": 24, "css": 12, "markdown": 36, "md": 36,
}


def _block(btype, **payload):
    b = {"block_type": btype, "children": []}
    b.update(payload)
    return b


_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")


def _split_table_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def md_to_blocks(md):
    blocks = []
    counter = [0]
    def new_id():
        counter[0] += 1
        return f"b{counter[0]:04d}"

    indent_stack = []

    def attach(block):
        """Append block to the right parent based on indent_stack; record indent on block via stack entry."""
        if indent_stack:
            parent_block = indent_stack[-1][1]
            parent_block["children"].append(block["block_id"])
        blocks.append(block)

    def push_list_item(indent, block):
        while indent_stack and indent_stack[-1][0] >= indent:
            indent_stack.pop()
        if indent_stack:
            indent_stack[-1][1]["children"].append(block["block_id"])
        blocks.append(block)
        if len(indent_stack) < MAX_NEST_DEPTH:
            indent_stack.append((indent, block))

    def reset_stack():
        indent_stack.clear()

    lines = md.replace("\r\n", "\n").split("\n")
    i, n = 0, len(lines)
    while i < n:
        raw = lines[i]
        stripped = raw.rstrip()
        if not stripped.strip():
            i += 1
            continue
        leading = len(raw) - len(raw.lstrip(" "))
        if re.match(r"^\s*(\-\-\-|\*\*\*|___)\s*$", stripped):
            reset_stack()
            blocks.append({"block_id": new_id(), **_block(BTYPE_DIVIDER, divider={})})
            i += 1
            continue
        m = re.match(r"^\s*```(\w*)\s*$", stripped)
        if m:
            reset_stack()
            lang = (m.group(1) or "").lower()
            i += 1
            buf = []
            while i < n and not re.match(r"^\s*```\s*$", lines[i]):
                buf.append(lines[i])
                i += 1
            if i < n:
                i += 1
            content = "\n".join(buf)
            blocks.append({"block_id": new_id(),
                           **_block(BTYPE_CODE, code={"elements": [_text_run(content)],
                                                     "style": {"language": LANG_MAP.get(lang, 1), "wrap": True}})})
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            reset_stack()
            level = len(m.group(1))
            text = m.group(2)
            btype = BTYPE_HEADING[level]
            key = f"heading{level}"
            blocks.append({"block_id": new_id(),
                           **_block(btype, **{key: {"elements": _parse_inline(text), "style": {}}})})
            i += 1
            continue
        m = re.match(r"^\s*>\s?(.*)$", stripped)
        if m:
            reset_stack()
            blocks.append({"block_id": new_id(),
                           **_block(BTYPE_QUOTE, quote={"elements": _parse_inline(m.group(1)), "style": {}})})
            i += 1
            continue
        m = re.match(r"^\s*[-*+]\s+(.*)$", stripped)
        if m:
            block = {"block_id": new_id(),
                     **_block(BTYPE_BULLET, bullet={"elements": _parse_inline(m.group(1)), "style": {}})}
            push_list_item(leading, block)
            i += 1
            continue
        m = re.match(r"^\s*\d+[\.\)]\s+(.*)$", stripped)
        if m:
            block = {"block_id": new_id(),
                     **_block(BTYPE_ORDERED, ordered={"elements": _parse_inline(m.group(1)), "style": {}})}
            push_list_item(leading, block)
            i += 1
            continue
        if "|" in stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            reset_stack()
            header_cells = _split_table_row(stripped)
            i += 2
            row_texts = []
            while i < n and "|" in lines[i] and lines[i].strip():
                row_texts.append(_split_table_row(lines[i].rstrip()))
                i += 1
            cols = len(header_cells)
            all_rows = [header_cells] + row_texts
            for r_idx, row in enumerate(all_rows):
                if len(row) < cols:
                    row.extend([""] * (cols - len(row)))
                elif len(row) > cols:
                    all_rows[r_idx] = row[:cols]
            cell_ids = []
            cell_blocks = []
            for row in all_rows:
                for cell_text in row:
                    inner_id = new_id()
                    inner_block = {"block_id": inner_id,
                                   **_block(BTYPE_TEXT,
                                            text={"elements": _parse_inline(cell_text), "style": {}})}
                    cell_id = new_id()
                    cell_block = {"block_id": cell_id,
                                  **_block(BTYPE_TABLE_CELL, table_cell={})}
                    cell_block["children"].append(inner_id)
                    cell_ids.append(cell_id)
                    cell_blocks.append(cell_block)
                    cell_blocks.append(inner_block)
            table_block = {"block_id": new_id(),
                           **_block(BTYPE_TABLE,
                                    table={"property": {"row_size": len(all_rows),
                                                        "column_size": cols,
                                                        "header_row": True}})}
            table_block["children"] = list(cell_ids)
            blocks.append(table_block)
            blocks.extend(cell_blocks)
            continue
        reset_stack()
        para = [stripped]
        i += 1
        while i < n and lines[i].strip() and not re.match(
            r"^\s*(#{1,6}\s|>|[-*+]\s|\d+[\.\)]\s|```|---|\*\*\*|___)", lines[i]
        ):
            para.append(lines[i].rstrip())
            i += 1
        text = " ".join(para)
        blocks.append({"block_id": new_id(),
                       **_block(BTYPE_TEXT, text={"elements": _parse_inline(text), "style": {}})})
    return blocks


def blocks_to_text(blocks):
    """Best-effort dump of doc blocks into plain markdown-ish text. Used by get-doc."""
    out = []
    by_id = {b["block_id"]: b for b in blocks}
    if not blocks:
        return ""
    page = blocks[0]
    for cid in (page.get("children") or []):
        b = by_id.get(cid)
        if not b:
            continue
        bt = b.get("block_type")
        def runs(payload):
            return "".join((e.get("text_run", {}).get("content") or "")
                           for e in (payload.get("elements") or []))
        if bt == BTYPE_TEXT:
            out.append(runs(b.get("text", {})))
        elif bt in BTYPE_HEADING.values():
            level = next((k for k, v in BTYPE_HEADING.items() if v == bt), 1)
            payload = b.get(f"heading{level}", {})
            out.append("#" * level + " " + runs(payload))
        elif bt == BTYPE_BULLET:
            out.append("- " + runs(b.get("bullet", {})))
        elif bt == BTYPE_ORDERED:
            out.append("1. " + runs(b.get("ordered", {})))
        elif bt == BTYPE_QUOTE:
            out.append("> " + runs(b.get("quote", {})))
        elif bt == BTYPE_CODE:
            out.append("```")
            out.append(runs(b.get("code", {})))
            out.append("```")
        elif bt == BTYPE_DIVIDER:
            out.append("---")
    return "\n".join(out)


# ---- bitable --------------------------------------------------------------

BITABLE_TYPE_MAP = {
    "text": 1, "number": 2, "single_select": 3, "multi_select": 4, "date": 5,
    "checkbox": 7, "person": 11, "url": 15, "attachment": 17,
    "created_time": 1001, "updated_time": 1002, "auto_number": 1003,
}


def bitable_list_tables(token, app_token):
    r = http("GET", f"/open-apis/bitable/v1/apps/{app_token}/tables", token=token)
    if r.get("code") != 0:
        sys.exit(f"bitable list tables error: {r}")
    return r["data"]["items"]


def bitable_list_fields(token, app_token, table_id):
    r = http("GET", f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields", token=token)
    if r.get("code") != 0:
        sys.exit(f"bitable list fields error: {r}")
    return r["data"]["items"]


def bitable_create_field(token, app_token, table_id, field_name, type_int, property_=None):
    body = {"field_name": field_name, "type": type_int}
    if property_:
        body["property"] = property_
    r = http("POST", f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields",
             token=token, body=body)
    if r.get("code") != 0:
        sys.exit(f"bitable create field {field_name!r} error: {r}")


def bitable_delete_field(token, app_token, table_id, field_id):
    http("DELETE", f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields/{field_id}",
         token=token)


def bitable_batch_insert(token, app_token, table_id, records, batch_size=500):
    if not records:
        return 0
    inserted = 0
    for i in range(0, len(records), batch_size):
        chunk = records[i:i + batch_size]
        r = http("POST",
                 f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_create",
                 token=token, body={"records": [{"fields": rec} for rec in chunk]})
        if r.get("code") != 0:
            sys.exit(f"bitable batch_create error: {r}")
        inserted += len(r["data"]["records"])
    return inserted


def bitable_list_records(token, app_token, table_id):
    """Returns full records (id + fields) for list-bitable-rows."""
    items, page_token = [], None
    while True:
        q = {"page_size": 500}
        if page_token:
            q["page_token"] = page_token
        r = http("GET", f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records",
                 token=token, query=q)
        if r.get("code") != 0:
            sys.exit(f"bitable list records error: {r}")
        # 空表时飞书返回 items=None (跟 list_children/get_doc_blocks 一致, 都走 `or` 兜底)
        data = r.get("data") or {}
        items.extend(data.get("items") or [])
        if not data.get("has_more"):
            break
        page_token = data.get("page_token")
    return items


def bitable_batch_delete(token, app_token, table_id, record_ids, batch_size=500):
    for i in range(0, len(record_ids), batch_size):
        chunk = record_ids[i:i + batch_size]
        http("POST", f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_delete",
             token=token, body={"records": chunk})


def bitable_update_record(token, app_token, table_id, record_id, fields):
    """PUT /records/{record_id} — update a single existing row (T6)."""
    r = http("PUT",
             f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/{record_id}",
             token=token, body={"fields": fields})
    if r.get("code") != 0:
        sys.exit(f"bitable update_record error: {r}")
    return r["data"]["record"]


def normalize_schema(schema):
    normed = []
    for f in schema:
        name = f.get("name") or f.get("field_name")
        type_name = (f.get("type") or "text").lower()
        if not name:
            sys.exit(f"schema entry missing 'name': {f}")
        if type_name not in BITABLE_TYPE_MAP:
            sys.exit(f"unsupported field type {type_name!r} (valid: {sorted(BITABLE_TYPE_MAP)})")
        normed.append({"name": name, "type_int": BITABLE_TYPE_MAP[type_name],
                       "property": f.get("property")})
    return normed


def _ai_prefixed(title: str, no_ai_prefix: bool) -> str:
    """保持调用方提供的标题；保留旧参数以兼容已有命令。"""
    return title


# ---- subcommands ----------------------------------------------------------

def _read_md_arg(args):
    if args.content_file:
        with open(args.content_file, "r", encoding="utf-8") as f:
            return f.read()
    if args.content is not None:
        return args.content
    return sys.stdin.read()


def _write_into_node(args):
    """--node-token：直接写进指定的已有文档（不按标题找、不新建、不改标题）。"""
    md = _read_md_arg(args)
    if not md.strip():
        sys.exit("empty content")
    token = tenant_access_token()
    _, real_token = parse_parent(args.node_token)
    node = resolve_node(token, real_token)
    if node.get("obj_type") != "docx":
        sys.exit(f"node {real_token} is {node.get('obj_type')}, not docx")
    document_id = node["obj_token"]
    if not larkcli.available():
        sys.exit("[fs-wiki] --node-token 需要 lark-cli；先执行 python3 "
                 f"{_HERE.parent / 'larkcli.py'} install")
    if args.mode == "append":
        _lc_update(token, document_id, ["--command", "append"], md_compat.to_lark_markdown(md))
        print("[fs-wiki] 已追加到文末", file=sys.stderr)
    else:
        _lc_write_doc(token, document_id, node.get("title") or "", md, args.allow_overwrite)
    print(f"ok updated type=docx title={node.get('title', '')!r} url={wiki_url(node['node_token'])} "
          f"node_token={node['node_token']} mode={args.mode}")


def cmd_create_or_update_doc(args):
    if getattr(args, "node_token", None):
        return _write_into_node(args)
    if not args.title:
        sys.exit("--title is required (or pass --node-token to write into an existing doc)")
    args.title = _ai_prefixed(args.title, getattr(args, "no_ai_prefix", False))
    if args.mode == "append" and not larkcli.available():
        sys.exit("[fs-wiki] append 需要 lark-cli；请先运行 setup.sh")
    token = tenant_access_token()
    if getattr(args, "doc_class", None):
        if not getattr(args, "story_id", None):
            sys.exit("--doc-class requires --story-id")
        space_id, parent_node_token = resolve_doc_class_parent(
            token, args.doc_class, args.story_id, args.parent,
            story_folder=getattr(args, "story_folder", None))
    else:
        space_id, parent_node_token = parse_parent(args.parent)
        parent = resolve_node(token, parent_node_token)
        space_id = parent["space_id"]

    md = _read_md_arg(args)
    if not md.strip():
        sys.exit("empty content")

    sibling = find_sibling_by_title(token, space_id, parent_node_token, args.title)
    if sibling and sibling.get("obj_type") != "docx":
        sys.exit(f"node {args.title!r} exists but is {sibling.get('obj_type')}, not docx")

    if larkcli.available():
        if sibling:
            node_token, document_id, action = sibling["node_token"], sibling["obj_token"], "updated"
        else:
            node = create_wiki_node(token, space_id, parent_node_token, args.title, "docx")
            node_token, document_id, action = node["node_token"], node["obj_token"], "created"
        if args.mode == "append":
            _lc_update(token, document_id, ["--command", "append"], md_compat.to_lark_markdown(md))
        else:
            _lc_write_doc(token, document_id, args.title, md, args.allow_overwrite)
        print(f"ok {action} type=docx title={args.title!r} url={wiki_url(node_token)} "
              f"node_token={node_token}")
        return

    _warn_degraded("写入：更新会整篇清空重写，手工调整（列宽、链接等）会丢失")
    if sibling:
        node_token = sibling["node_token"]
        document_id = sibling["obj_token"]
        action = "updated"
        all_blocks = get_doc_blocks(token, document_id)
        page = all_blocks[0]
        child_ids = page.get("children", []) or []
        if child_ids and not args.allow_overwrite:
            sys.exit("[fs-wiki] lark-cli 不可用，只能整篇清空重写，已停止。"
                     "装好 lark-cli 后可按块修改；确认可以整篇覆盖时加 --allow-overwrite")
        if child_ids:
            http("DELETE",
                 f"/open-apis/docx/v1/documents/{document_id}/blocks/{page['block_id']}/children/batch_delete",
                 token=token, body={"start_index": 0, "end_index": len(child_ids)})
        parent_block_id = page["block_id"]
    else:
        node = create_wiki_node(token, space_id, parent_node_token, args.title, "docx")
        node_token = node["node_token"]
        document_id = node["obj_token"]
        parent_block_id = document_id
        action = "created"

    descendants = md_to_blocks(md)
    if not descendants:
        sys.exit("no blocks parsed from content")
    append_blocks_batched(token, document_id, parent_block_id, descendants)

    print(f"ok {action} type=docx title={args.title!r} url={wiki_url(node_token)} "
          f"node_token={node_token}")


# ---- lark-cli docx 读写 -----------------------------------------------------

def _warn_degraded(what):
    print(f"[fs-wiki] lark-cli 不可用，已降级到旧实现（{what}）。"
          f"安装：python3 {_HERE.parent / 'larkcli.py'} install", file=sys.stderr)


def _lc(token, args, files=None):
    try:
        return larkcli.run(args, app_id=cred_get("LARK_APP_ID"), tenant_token=token,
                           files=files)
    except larkcli.LarkCliError as e:
        sys.exit(f"[fs-wiki] {e}")


def _lc_fetch(token, document_id, *extra):
    return _lc(token, ["docs", "+fetch", "--doc", document_id, *extra])["document"]


def _lc_update(token, document_id, op_args, content=None):
    files = {"content.md": content} if content is not None else None
    args = ["docs", "+update", "--doc", document_id, *op_args]
    if content is not None:
        args += ["--doc-format", "markdown", "--content", "@./content.md"]
    data = _lc(token, args, files=files)
    for w in data.get("warnings") or []:
        print(f"[fs-wiki] lark-cli 警告: {w}", file=sys.stderr)
    return data


def _docx_revision(token, document_id):
    r = http("GET", f"/open-apis/docx/v1/documents/{document_id}", token=token)
    rev = ((r.get("data") or {}).get("document") or {}).get("revision_id")
    return rev if r.get("code") == 0 else None


def _apply_op(token, document_id, op):
    """执行一个块操作；失败抛 LarkCliError（不退出进程，由调用方报告进度）。"""
    cmd = op["command"]
    content = op.get("content")
    if cmd == "append":
        args = ["--command", "append"]
    elif cmd == "block_insert_after":
        args = ["--command", cmd, "--block-id", op["block_id"]]
    elif cmd == "block_replace" and op["start"] == op["end"]:
        args = ["--command", cmd, "--block-id", op["start"]]
    elif cmd in ("block_replace", "block_delete"):
        args = ["--command", cmd, "--start-block-id", op["start"], "--end-block-id", op["end"]]
    else:
        raise larkcli.LarkCliError(f"未知操作 {cmd}")
    full = ["docs", "+update", "--doc", document_id, *args]
    if content is not None:
        full += ["--doc-format", "markdown", "--content", "@./content.md"]
    data = larkcli.run(full, app_id=cred_get("LARK_APP_ID"), tenant_token=token,
                       files={"content.md": content} if content is not None else None)
    for w in data.get("warnings") or []:
        print(f"[fs-wiki] lark-cli 警告: {w}", file=sys.stderr)


def _assert_revision(token, document_id, revision):
    """写前复核，不能确认版本时停止；这不是服务端原子比较交换。"""
    current = _docx_revision(token, document_id)
    if current is None:
        sys.exit("[fs-wiki] 无法复核远端版本，已停止，没有写入。请检查权限或网络后重试")
    if str(current) != str(revision):
        sys.exit(f"[fs-wiki] 读取后文档又被修改过（版本 {revision} → {current}），已停止，没有写入。请重新 get-doc 合并后重试")


def _lc_write_doc(token, document_id, title, md, allow_overwrite=False):
    """把本地 Markdown 写进已有 docx，按最小粒度修改：
    1. 块级：只替换 / 插入 / 删除有变化的顶层块；表格行列数不变时只改变化的单元格（保留列宽）
    2. 块数对不上时退回章节级：只替换有变化的章节
    3. 都对不上时默认拒绝写入（整篇覆盖会丢列宽、评论、手工改动），
       只有 allow_overwrite=True（--allow-overwrite）才整篇覆盖。"""
    local = md_compat.to_lark_markdown(md)
    xml_doc = _lc_fetch(token, document_id, "--detail", "with-ids")
    revision = xml_doc.get("revision_id")
    if revision is None or str(revision) == "-1":
        sys.exit("[fs-wiki] 读取结果缺少版本号，已停止，没有写入")
    rev = str(revision)
    md_doc = _lc_fetch(token, document_id, "--doc-format", "markdown", "--revision-id", rev)
    remote_md, remote_xml = md_doc.get("content") or "", xml_doc.get("content") or ""
    level = "块"
    ops = md_compat.plan_block_ops(local, remote_md, remote_xml)
    if ops is None:
        level = "章节"
        ops = md_compat.plan_section_ops(local, remote_md, remote_xml)
    if ops is None:
        if not allow_overwrite:
            sys.exit("[fs-wiki] 远端结构无法按章节对齐，已停止，没有写入任何内容。"
                     "整篇覆盖会丢失飞书上手调的列宽、评论和手工改动；"
                     "确认可以覆盖时加 --allow-overwrite 重试，或改用 --mode append")
        _assert_revision(token, document_id, rev)
        print("[fs-wiki] 远端结构无法按章节对齐，按 --allow-overwrite 整篇覆盖", file=sys.stderr)
        _lc_update(token, document_id, ["--command", "overwrite"],
                   md_compat.title_block(title) + local)
        return
    if not ops:
        print(f"[fs-wiki] 按{level}更新：0 处改动", file=sys.stderr)
        return
    # 规划用的是 rev 版本的块 ID；--revision-id 实测不会拒绝旧基线写入，所以写前自己复核一次
    _assert_revision(token, document_id, rev)
    # ops 已按从后往前排序，前面块的 ID 在执行过程中保持有效
    for k, op in enumerate(ops):
        try:
            _apply_op(token, document_id, op)
        except larkcli.LarkCliError as e:
            sys.exit(f"[fs-wiki] 第 {k + 1}/{len(ops)} 处修改失败，前 {k} 处已写入、文档处于部分更新状态："
                     f"{e}。请 get-doc 查看当前内容，合并后重试")
    print(f"[fs-wiki] 按{level}更新：{len(ops)} 处改动", file=sys.stderr)


def cmd_get_doc(args):
    token = tenant_access_token()
    node = resolve_target(token, args, want_obj_type="docx")
    if not node:
        sys.exit(f"docx not found: title={args.title!r}")
    document_id = node["obj_token"]
    if larkcli.available():
        xml_doc = _lc_fetch(token, document_id, "--detail", "with-ids")
        revision_id = xml_doc.get("revision_id")
        if revision_id is None:
            sys.exit("[fs-wiki] 读取结果缺少版本号，无法保证 Markdown 与 XML 来自同一版本")
        doc = _lc_fetch(token, document_id, "--doc-format", "markdown",
                        "--revision-id", str(revision_id))
        exported = doc.get("content") or ""
        restored = md_compat.restore_red_spans(exported, xml_doc.get("content") or "")
        lossy = restored is None
        if lossy:
            print("[fs-wiki] 无法从 XML 唯一恢复红色样式，读取有损；请勿将此副本直接用于覆盖同步", file=sys.stderr)
        text = md_compat.from_lark_markdown(exported if lossy else restored, node.get("title"))
    else:
        _warn_degraded("读取：表格、嵌套列表和行内样式会丢失")
        text = blocks_to_text(get_doc_blocks(token, document_id))
        revision_id, lossy = None, True
    if getattr(args, "with_meta", False):
        text = json.dumps({"content": text, "revision_id": revision_id, "lossy": lossy},
                          ensure_ascii=False)
    if getattr(args, "out_file", None):
        Path(args.out_file).write_text(text, encoding="utf-8")
    else:
        print(text)


def cmd_delete_doc(args):
    if not getattr(args, "yes", False):
        sys.exit("[fs-wiki] 删除不可逆；核对目标并确认后传 --yes。子节点会保留并提升到父节点")
    if not larkcli.available():
        sys.exit("[fs-wiki] 删除需要 lark-cli；请先运行 setup.sh，或在飞书界面手动删除")
    token = tenant_access_token()
    node = resolve_target(token, args, want_obj_type="docx")
    if not node:
        sys.exit(f"docx not found: title={args.title!r}")
    result = _lc(token, ["wiki", "+node-delete", "--node-token", node["node_token"],
                        "--obj-type", "wiki", "--space-id", node["space_id"],
                        "--include-children=false", "--yes"])
    # CLI 可返回异步任务；不把提交删除请求误报为已验证删除完成。
    print(json.dumps({"action": "deletion_requested", "node_token": node["node_token"],
                      "result": result}, ensure_ascii=False))


def cmd_move_doc(args):
    """移动节点到新父节点 (P3 末期新增)。

    POST /open-apis/wiki/v2/spaces/<space_id>/nodes/<node_token>/move

    输入:
      --node-token: 要移动的节点 (或 --title 走 sibling 查找)
      --target-parent: 新父节点 token (在同 wiki 空间内)
    """
    token = tenant_access_token()
    if getattr(args, "node_token", None):
        # F4 修复: 兼容完整 wiki URL
        _, real_token = parse_parent(args.node_token)
        src = resolve_node(token, real_token)
    else:
        src = resolve_target(token, args)
        if not src:
            sys.exit(f"source node not found: title={args.title!r}")
    space_id = src["space_id"]
    node_token = src["node_token"]
    target_parent = args.target_parent
    if "/wiki/" in target_parent:
        # URL → token
        import re as _re
        m = _re.search(r"/wiki/([A-Za-z0-9]+)", target_parent)
        if m:
            target_parent = m.group(1)
    r = http("POST",
             f"/open-apis/wiki/v2/spaces/{space_id}/nodes/{node_token}/move",
             token=token,
             body={"target_parent_token": target_parent, "target_space_id": space_id})
    if r.get("code") != 0:
        sys.exit(f"move docx error: {r}")
    info = r["data"]["node"]
    print(f"ok moved title={info.get('title')!r} from={src.get('parent_node_token','')} to={target_parent} node_token={node_token}")


def cmd_create_or_update_bitable(args):
    args.title = _ai_prefixed(args.title, getattr(args, "no_ai_prefix", False))
    token = tenant_access_token()
    space_id, parent_node_token = parse_parent(args.parent)
    parent = resolve_node(token, parent_node_token)
    space_id = parent["space_id"]

    schema = _load_json_arg(args.schema, "--schema")
    rows = _load_json_arg(args.rows, "--rows") if args.rows else []
    if not isinstance(schema, list):
        sys.exit("--schema must be a JSON array of {name,type,property?}")
    if rows and not isinstance(rows, list):
        sys.exit("--rows must be a JSON array of {field_name: value} dicts")

    schema_entries = normalize_schema(schema)

    sibling = find_sibling_by_title(token, space_id, parent_node_token, args.title)
    if sibling:
        if sibling.get("obj_type") != "bitable":
            sys.exit(f"node {args.title!r} exists but is {sibling.get('obj_type')}, not bitable")
        node_token = sibling["node_token"]
        app_token = sibling["obj_token"]
        action = "updated"
        tables = bitable_list_tables(token, app_token)
        if not tables:
            sys.exit(f"existing bitable {app_token} has no tables")
        table_id = tables[0]["table_id"]
        existing_fields = {f["field_name"]: f for f in bitable_list_fields(token, app_token, table_id)}
        for entry in schema_entries:
            if entry["name"] not in existing_fields:
                bitable_create_field(token, app_token, table_id,
                                     entry["name"], entry["type_int"], entry.get("property"))
        if args.replace:
            old_ids = [it["record_id"] for it in bitable_list_records(token, app_token, table_id)]
            if old_ids:
                bitable_batch_delete(token, app_token, table_id, old_ids)
    else:
        node = create_wiki_node(token, space_id, parent_node_token, args.title, "bitable")
        node_token = node["node_token"]
        app_token = node["obj_token"]
        action = "created"
        tables = bitable_list_tables(token, app_token)
        table_id = tables[0]["table_id"]
        default_fields = bitable_list_fields(token, app_token, table_id)
        primary_id = next((f["field_id"] for f in default_fields if f.get("is_primary")), None)
        wanted_names = {e["name"] for e in schema_entries}
        if schema_entries:
            first_entry = schema_entries[0]
            if primary_id and first_entry["name"] not in {f["field_name"] for f in default_fields}:
                if first_entry["type_int"] == 1:
                    http("PUT",
                         f"/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields/{primary_id}",
                         token=token, body={"field_name": first_entry["name"], "type": 1})
                    schema_entries = schema_entries[1:]
            for f in default_fields:
                if f.get("is_primary"):
                    continue
                if f["field_name"] not in wanted_names:
                    bitable_delete_field(token, app_token, table_id, f["field_id"])
            for entry in schema_entries:
                bitable_create_field(token, app_token, table_id,
                                     entry["name"], entry["type_int"], entry.get("property"))

    inserted = 0
    if rows:
        inserted = bitable_batch_insert(token, app_token, table_id, rows)
    url = wiki_url(node_token)
    print(f"ok {action} type=bitable title={args.title!r} url={url} rows_inserted={inserted}")


def cmd_list_bitable_rows(args):
    token = tenant_access_token()
    node = resolve_target(token, args, want_obj_type="bitable")
    if not node:
        sys.exit(f"bitable not found: title={args.title!r}")
    app_token = node["obj_token"]
    tables = bitable_list_tables(token, app_token)
    if not tables:
        sys.exit("bitable has no tables")
    table_id = tables[0]["table_id"]
    items = bitable_list_records(token, app_token, table_id)
    out = [{"record_id": it["record_id"], "fields": it.get("fields", {})} for it in items]
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_delete_bitable_rows(args):
    token = tenant_access_token()
    node = resolve_target(token, args, want_obj_type="bitable")
    if not node:
        sys.exit(f"bitable not found: title={args.title!r}")
    app_token = node["obj_token"]
    tables = bitable_list_tables(token, app_token)
    table_id = tables[0]["table_id"]
    ids = [s.strip() for s in args.record_ids.split(",") if s.strip()]
    if not ids:
        sys.exit("--record-ids is empty")
    bitable_batch_delete(token, app_token, table_id, ids)
    print(f"ok deleted type=bitable title={args.title!r} rows={len(ids)}")


def cmd_upsert_bitable_row(args):
    """Match a row by --match-field value and PUT update it; insert if absent.

    Used by the milestone five-state model (T6): each story is one row keyed by
    requirement_id; stage transitions update the same row instead of appending.
    """
    token = tenant_access_token()
    node = resolve_target(token, args, want_obj_type="bitable")
    if not node:
        sys.exit(f"bitable not found: title={args.title!r}")
    app_token = node["obj_token"]
    tables = bitable_list_tables(token, app_token)
    if not tables:
        sys.exit(f"bitable {app_token} has no tables")
    table_id = tables[0]["table_id"]

    fields_payload = _load_json_arg(args.fields, "--fields")
    if not isinstance(fields_payload, dict):
        sys.exit("--fields must be a JSON object {field_name: value}")
    if args.match_field not in fields_payload:
        sys.exit(f"--match-field {args.match_field!r} not present in --fields payload")
    match_value = fields_payload[args.match_field]

    items = bitable_list_records(token, app_token, table_id)
    matched = None
    for it in items:
        cell = (it.get("fields") or {}).get(args.match_field)
        if _bitable_cell_eq(cell, match_value):
            matched = it
            break

    node_token = node["node_token"]
    url = wiki_url(node_token)
    if matched:
        bitable_update_record(token, app_token, table_id,
                              matched["record_id"], fields_payload)
        print(f"ok updated type=bitable title={args.title!r} url={url} "
              f"record_id={matched['record_id']} match={args.match_field}={match_value!r}")
    else:
        inserted = bitable_batch_insert(token, app_token, table_id, [fields_payload])
        print(f"ok inserted type=bitable title={args.title!r} url={url} "
              f"rows_inserted={inserted} match={args.match_field}={match_value!r}")


def _bitable_cell_eq(cell, value):
    """Bitable text cells are returned as a list of run dicts; flatten to text."""
    if cell == value:
        return True
    if isinstance(cell, list):
        flat = "".join(
            (run.get("text") or "") if isinstance(run, dict) else str(run)
            for run in cell
        )
        return flat == value
    return False


def _load_json_arg(value, flag):
    if value is None:
        sys.exit(f"{flag} is required")
    if os.path.isfile(value):
        with open(value, "r", encoding="utf-8") as f:
            return json.load(f)
    try:
        return json.loads(value)
    except json.JSONDecodeError as e:
        sys.exit(f"{flag} must be a path to a JSON file or a JSON literal: {e}")


# ---- main -----------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(description="fs-wiki: CRUD on Feishu wiki docx + bitable nodes")
    p.add_argument("--parent", help="wiki URL or node_token of the parent node; defaults to FS_WIKI_DEFAULT_PARENT")
    sub = p.add_subparsers(dest="cmd", required=True)

    s1 = sub.add_parser("create-or-update-doc")
    s1.add_argument("--title", help="required unless --node-token is given")
    s1.add_argument("--node-token",
                    help="write into this existing docx (wiki URL or token) instead of "
                         "finding / creating a child by title; title is left unchanged")
    s1.add_argument("--allow-overwrite", action="store_true",
                    help="when sections cannot be aligned, overwrite the whole doc instead of "
                         "stopping (loses hand-tuned widths / comments)")
    s1.add_argument("--mode", choices=["patch", "append"], default="patch",
                    help="patch = make the doc match the content "
                         "(only changed sections touched); append = add to the end")
    s1.add_argument("--content", help="markdown content (string)")
    s1.add_argument("--content-file", help="path to a markdown file")
    s1.add_argument("--doc-class",
                    choices=["requirement", "design", "project", "develop", "test"],
                    help="enable three-tier resolver: place under "
                         "<wiki-root>/<category>/<story-id>/<title>")
    s1.add_argument("--story-id",
                    help="story id, used as the second-tier subnode title; "
                         "required when --doc-class is given")
    s1.add_argument("--story-folder",
                    help="D45/D53: --doc-class design/test 用; <title>[<id>] 字面值, "
                         "design/test 类多份文档会聚合到这个中间节点下 "
                         "(其他 doc-class 不需要传, 单文档直挂 <category>/)")
    s1.add_argument("--no-ai-prefix", action="store_true",
                    help="compatibility option; titles are preserved unchanged")
    s1.set_defaults(func=cmd_create_or_update_doc)

    s2 = sub.add_parser("get-doc")
    s2.add_argument("--title")
    s2.add_argument("--node-token", help="bypass title lookup")
    s2.add_argument("--with-meta", action="store_true",
                    help="output JSON {content, revision_id, lossy} instead of plain markdown")
    s2.add_argument("--out-file",
                    help="write the doc text to this path instead of stdout "
                         "(e.g. for a later sync step)")
    s2.set_defaults(func=cmd_get_doc)

    s3 = sub.add_parser("delete-doc")
    s3.add_argument("--title")
    s3.add_argument("--node-token", help="existing docx wiki URL or node token")
    s3.add_argument("--yes", action="store_true", help="confirm irreversible deletion; preserve children")
    s3.set_defaults(func=cmd_delete_doc)

    s3m = sub.add_parser("move-doc",
                         help="移动 wiki 节点到新父节点 (同空间内)")
    s3m.add_argument("--node-token", help="要移动的节点 token (或用 --title 查 sibling)")
    s3m.add_argument("--title", help="按 title 在 --parent 下找 sibling 来定位待移动节点")
    s3m.add_argument("--target-parent", required=True,
                     help="新父节点 token 或 wiki URL")
    s3m.set_defaults(func=cmd_move_doc)

    s4 = sub.add_parser("create-or-update-bitable")
    s4.add_argument("--title", required=True)
    s4.add_argument("--schema", required=True)
    s4.add_argument("--rows")
    s4.add_argument("--replace", action="store_true")
    s4.add_argument("--no-ai-prefix", action="store_true",
                    help="compatibility option; titles are preserved unchanged")
    s4.set_defaults(func=cmd_create_or_update_bitable)

    s5 = sub.add_parser("list-bitable-rows")
    s5.add_argument("--title", required=True)
    s5.set_defaults(func=cmd_list_bitable_rows)

    s6 = sub.add_parser("delete-bitable-rows")
    s6.add_argument("--title", required=True)
    s6.add_argument("--record-ids", required=True, help="comma-separated record_ids")
    s6.set_defaults(func=cmd_delete_bitable_rows)

    s7 = sub.add_parser("upsert-bitable-row",
                        help="match a row by a key field and update it in place; "
                             "insert if no match (T6 milestone five-state model)")
    s7.add_argument("--title")
    s7.add_argument("--node-token", help="bypass title lookup; pass the bitable node_token directly")
    s7.add_argument("--match-field", required=True,
                    help="field name to match an existing row by (e.g. 需求ID)")
    s7.add_argument("--fields", required=True,
                    help="JSON object {field_name: value} or path to such a file; "
                         "must contain --match-field")
    s7.set_defaults(func=cmd_upsert_bitable_row)

    for parser in sub.choices.values():
        parser.add_argument("--parent", default=argparse.SUPPRESS,
                            help="parent wiki URL or node token; ignored with --doc-class")

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
