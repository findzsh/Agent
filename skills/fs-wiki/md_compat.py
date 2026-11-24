"""fs-wiki ↔ lark-cli 的 Markdown 兼容层（纯函数，不联网）。

lark-cli 的 `--doc-format markdown` 与 fs-wiki 历来接受的 Markdown 有几处语义差异，
本模块负责抹平，并提供"按章节对比"所需的切分、规范化与操作规划：

- `to_lark_markdown`：本地 Markdown → 写入 lark-cli 的 Markdown
  * 正文里的 `<` 会被 lark-cli 当成 XML 标签吞掉（实测 `<title>[<id>]` 之后整句丢失）→ 转义为 `\\<`
  * `$` 会被当成公式定界 → 转义为 `\\$`
  * `==文字==`（fs-wiki 约定的标红）→ `<span text-color="red">文字</span>`
  * 相对链接 lark-cli 会静默丢掉链接 → 沿用旧行为渲染成 `文字 (路径)`
  * 图片沿用旧行为渲染成文字 `[图片: 地址]`（不让 lark-cli 去下载）
  * 代码块、行内代码原样保留
- `from_lark_markdown`：lark-cli 导出 → 本地 Markdown（去掉 `<title>` 行、去转义、表格分隔行补成 `---`）
- `comparable`：两边比较前的规范化（去转义、保留样式和列表层级、统一列表/表格写法）
- `plan_section_ops`：本地与远端按"标题"切成章节，只为有变化的章节生成 lark-cli 操作
"""

from __future__ import annotations

import difflib
import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import List, Optional

_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_HEADING_RE = re.compile(r"^#{1,6}\s+\S")
_TITLE_LINE_RE = re.compile(r"^\s*<title[^>]*>.*</title>\s*$")
_TABLE_SEP_CELL_RE = re.compile(r"^\s*:?-+:?\s*$")

# 行内：图片 / 链接 / ==标红==，按出现顺序整体匹配
_INLINE_RE = re.compile(
    r"!\[(?P<img_alt>[^\]]*)\]\((?P<img_src>[^)]+)\)"
    r"|\[(?P<link_text>[^\]]+)\]\((?P<link_href>[^)]+)\)"
    r"|==(?P<red>[^=\n]+?)=="
)
_CODE_SPAN_RE = re.compile(r"(`+)(.+?)\1")


# ---- 通用：按代码块切行 ----------------------------------------------------

def _iter_lines(md: str):
    """逐行产出 (line, in_code)。围栏行本身算 in_code=True。"""
    in_code = False
    fence = ""
    for line in md.replace("\r\n", "\n").split("\n"):
        m = _FENCE_RE.match(line)
        if m:
            if not in_code:
                in_code, fence = True, m.group(1)
                yield line, True
                continue
            if line.strip().startswith(fence):
                yield line, True
                in_code, fence = False, ""
                continue
        yield line, in_code


def _map_outside_code_spans(line: str, fn) -> str:
    """只对行内代码之外的片段调用 fn。"""
    out, pos = [], 0
    for m in _CODE_SPAN_RE.finditer(line):
        out.append(fn(line[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(fn(line[pos:]))
    return "".join(out)


# ---- 本地 → lark-cli ------------------------------------------------------

def _escape_plain(text: str) -> str:
    """转义 lark-cli 会误解析的字符；已带反斜杠的保持不动。"""
    return re.sub(r"(?<!\\)([<$])", r"\\\1", text)


def _is_absolute_url(href: str) -> bool:
    return href.strip().lower().startswith(("http://", "https://", "ftp://", "mailto:"))


def _encode_href(href: str) -> str:
    return urllib.parse.quote(href.strip(), safe=":/?#[]@!$&'()*+,;=%")


def _convert_inline(text: str) -> str:
    out, pos = [], 0
    for m in _INLINE_RE.finditer(text):
        out.append(_escape_plain(text[pos:m.start()]))
        if m.group("img_src") is not None:
            out.append(f"\\[图片: {_escape_plain(m.group('img_src'))}\\]")
        elif m.group("link_href") is not None:
            label, href = m.group("link_text"), m.group("link_href")
            if _is_absolute_url(href):
                out.append(f"[{_escape_plain(label)}]({_encode_href(href)})")
            else:
                out.append(f"{_escape_plain(label)} ({_escape_plain(href)})")
        else:
            out.append(f'<span text-color="red">{_escape_plain(m.group("red"))}</span>')
        pos = m.end()
    out.append(_escape_plain(text[pos:]))
    return "".join(out)


def to_lark_markdown(md: str) -> str:
    lines = []
    for line, in_code in _iter_lines(md):
        lines.append(line if in_code else _map_outside_code_spans(line, _convert_inline))
    return "\n".join(lines)


def title_block(title: str) -> str:
    """整篇覆盖时放在正文前，防止首个 `# 标题` 被 lark-cli 当成文档标题改名（实测会改 wiki 节点名）。"""
    return f"<title>{html.escape(title, quote=False)}</title>\n\n"


# ---- lark-cli → 本地 ------------------------------------------------------

# 保留 `\|`：表格单元格里的竖线必须带转义
_UNESCAPE_RE = re.compile(r"\\([\\`*_\[\]$~<>#+\-.!{}()])")


def _is_table_sep(line: str) -> bool:
    s = line.strip()
    if "|" not in s or "-" not in s:
        return False
    cells = s.strip("|").split("|")
    return bool(cells) and all(_TABLE_SEP_CELL_RE.match(c) for c in cells)


def strip_title_line(md: str, title: Optional[str] = None) -> str:
    """去掉导出内容开头的文档标题行。

    lark-cli 导出标题有两种写法（2026-11 实测）：正文以一级标题开头时写 `<title>标题</title>`；
    否则（空文档、正文从二级标题或段落开始）直接写成 `# 标题`。后一种不去掉会被当成多出来的章节，
    按章节对齐失败。`# 标题` 只在与文档标题一致时才去掉。
    """
    lines = md.replace("\r\n", "\n").split("\n")
    idx = next((i for i, l in enumerate(lines) if l.strip()), None)
    if idx is None:
        return ""
    first = lines[idx]
    if _TITLE_LINE_RE.match(first) or (
            title and re.match(r"^#\s", first.strip())
            and comparable(first) == comparable(f"# {_escape_plain(title)}")):
        return "\n".join(lines[idx + 1:])
    return md


def xml_title(xml_content: str) -> str:
    try:
        root = ET.fromstring(f"<root>{xml_content}</root>")
    except ET.ParseError:
        return ""
    node = root.find("title")
    return "".join(node.itertext()).strip() if node is not None else ""


def from_lark_markdown(md: str, title: Optional[str] = None) -> str:
    """title: 文档标题，用来识别并去掉 `# 标题` 形式的标题行（见 strip_title_line）。"""
    lines = []
    for line, in_code in _iter_lines(strip_title_line(md, title)):
        if in_code:
            lines.append(line)
        elif _is_table_sep(line):
            n = len(line.strip().strip("|").split("|"))
            lines.append("|" + "|".join(["---"] * n) + "|")
        else:
            lines.append(_map_outside_code_spans(line, lambda t: _UNESCAPE_RE.sub(
                r"\1", re.sub(r'<span\s+text-color=[\"\']red[\"\']>(.*?)</span>', r"==\1==", t))))
    while lines and not lines[0].strip():
        lines.pop(0)
    if not any(l.strip() for l in lines):
        return ""
    return "\n".join(_space_blocks(lines)).rstrip() + "\n"


_LIST_LINE_RE = re.compile(r"^\s*([-*+]|\d+[.)])\s")


def _space_blocks(lines: List[str]) -> List[str]:
    """导出的每个块各占一行、块间没有空行；补上空行，否则表格会被并进上一段。
    连续的表格行、连续的列表项、代码块内部保持紧挨。"""
    out: List[str] = []
    prev_kind = None
    pending_blank = False
    for line, in_code in _iter_lines("\n".join(lines)):
        if not line.strip() and not in_code:
            pending_blank = True
            continue
        if in_code:
            kind = "code"
            if _FENCE_RE.match(line) and prev_kind != "code":
                prev_kind = None  # 围栏开头前要空行
        elif line.lstrip().startswith("|"):
            kind = "table"
        elif line.lstrip().startswith(">"):
            kind = "quote"
        elif _LIST_LINE_RE.match(line):
            kind = "list"
        else:
            kind = "text"
        # 相邻的两张表 / 两段引用之间原本有空行，去掉会被合并成一个块
        separate_same = kind in ("table", "quote") and pending_blank
        if out and (kind != prev_kind or kind == "text" or separate_same):
            out.append("")
        out.append(line)
        prev_kind = kind
        pending_blank = False
    return out


# ---- 比较 ----------------------------------------------------------------

_ANY_ESCAPE_RE = re.compile(r"\\(.)")


def comparable(md: str) -> str:
    """规范化成比较用的文本。两边都应先转成"lark-cli 形态"再调用本函数。

    列表按相对缩进深度比较，兼容两空格与四空格导出；保留 span 样式。
    """
    out = []
    list_indents = []
    for line, in_code in _iter_lines(md):
        if in_code:
            out.append(line.rstrip())
            continue
        s = line.strip()
        if not s or _TITLE_LINE_RE.match(s):
            continue
        if _is_table_sep(s):
            out.append("|-|")
            continue
        depth = ""
        if _LIST_LINE_RE.match(line):
            indent = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())
            while list_indents and indent < list_indents[-1]:
                list_indents.pop()
            if not list_indents or indent > list_indents[-1]:
                list_indents.append(indent)
            depth = "  " * (len(list_indents) - 1)
        else:
            list_indents.clear()
        s = _ANY_ESCAPE_RE.sub(r"\1", s)
        s = re.sub(r"^[*+]\s+", "- ", s)
        s = re.sub(r"^\d+[.)]\s+", "1. ", s)
        if s.startswith("|"):
            s = "|".join(c.strip() for c in s.strip("|").split("|"))
        s = re.sub(r"\s+", " ", s)
        out.append(depth + s)
    return "\n".join(out)


# ---- 章节切分与操作规划 ------------------------------------------------------

def split_sections(md: str) -> List[str]:
    """按标题切章节。第 0 节是首个标题之前的内容（可能为空串）。"""
    sections: List[List[str]] = [[]]
    for line, in_code in _iter_lines(md):
        if not in_code and _HEADING_RE.match(line):
            sections.append([])
        sections[-1].append(line)
    return ["\n".join(s).strip("\n") for s in sections]


_HEADING_TAGS = {f"h{i}" for i in range(1, 10)}


def remote_section_ids(xml_content: str) -> Optional[List[List[str]]]:
    """从 `docs +fetch --detail with-ids` 的 XML 里取每个章节的顶层块 ID。

    列表没有容器 ID，顶层块就是各个 <li>。任何解析不了或缺 ID 的情况返回 None，
    由调用方退回整篇覆盖。
    """
    try:
        root = ET.fromstring(f"<root>{xml_content}</root>")
    except ET.ParseError:
        return None
    sections: List[List[str]] = [[]]
    for child in root:
        if child.tag == "title":
            continue
        if child.tag in _HEADING_TAGS:
            sections.append([])
        bid = child.get("id")
        if bid:
            sections[-1].append(bid)
            continue
        li_ids = [li.get("id") for li in child if li.tag == "li"]
        if not li_ids or not all(li_ids):
            return None
        sections[-1].extend(li_ids)
    return sections


# ---- 块级对比（优先于章节级） --------------------------------------------------
#
# 块 = 文档的顶层块：标题、段落、引用、分隔线、代码块、整张表格、一个顶层列表项（连同其嵌套子项）。
# 与 `--detail with-ids` 的 XML 顶层块一一对应（<ul>/<ol> 无 ID，其下每个顶层 <li> 各算一块）。
# 有变化的块单独替换；表格行列数不变时只替换有变化的单元格，保留列宽。

_LIST_MARK_RE = re.compile(r"^([-*+]|\d+[.)])\s")
_HR_RE = re.compile(r"^(---|\*\*\*|___)\s*$")


def split_blocks(md: str) -> List[str]:
    blocks: List[List[str]] = []
    kind = None
    blank_before = False
    code_open = False

    def start(k, line):
        nonlocal kind
        blocks.append([line])
        kind = k

    for line, in_code in _iter_lines(md):
        s = line.strip()
        if in_code:
            if code_open:
                blocks[-1].append(line)
                code_open = not _FENCE_RE.match(line)  # 收尾围栏
            elif kind == "li" and line[:1] in (" ", "\t"):
                blocks[-1].append(line)  # 列表项下缩进的代码块属于该列表项（XML 里是 li 的子节点）
                code_open = True
            else:
                start("code", line)
                code_open = True
            blank_before = False
            continue
        code_open = False
        if kind == "code":
            kind = None
        if not s:
            blank_before = True
            continue
        indented = line[:1] in (" ", "\t")
        if not indented and _LIST_MARK_RE.match(s):
            start("li", line)
        elif kind == "li" and (indented or not blank_before) and not _HEADING_RE.match(s) \
                and not (s.startswith("|") and not indented):
            blocks[-1].append(line)
        elif _HEADING_RE.match(s) or _HR_RE.match(s):
            start("single", line)
        elif _LIST_MARK_RE.match(s):
            start("li", line)
        elif s.startswith("|") and kind == "table" and not blank_before:
            blocks[-1].append(line)
        elif s.startswith("|"):
            start("table", line)
        elif s.startswith(">") and kind == "quote" and not blank_before:
            blocks[-1].append(line)
        elif s.startswith(">"):
            start("quote", line)
        elif kind == "text" and not blank_before:
            blocks[-1].append(line)
        else:
            start("text", line)
        blank_before = False
    return ["\n".join(b) for b in blocks]


# 本地块 → 允许对应的 XML 顶层标签；XML 里出现不认识的标签时不做块级对齐（退回章节级）
_BLOCK_TAGS = {
    "heading": {f"h{i}" for i in range(1, 10)},
    "table": {"table"},
    "li": {"li", "checkbox"},
    "code": {"pre"},
    "quote": {"blockquote"},
    "hr": {"hr"},
    "text": {"p"},
}
_KNOWN_TAGS = set().union(*_BLOCK_TAGS.values())


def block_kind(block: str) -> str:
    s = block.lstrip()
    if _HEADING_RE.match(s):
        return "heading"
    if _HR_RE.match(s.strip()):
        return "hr"
    if _FENCE_RE.match(s):
        return "code"
    if s.startswith("|"):
        return "table"
    if s.startswith(">"):
        return "quote"
    if _LIST_MARK_RE.match(s):
        return "li"
    return "text"


def remote_blocks(xml_content: str) -> Optional[List[dict]]:
    """XML 顶层块：[{id, tag, cells}]；cells 为表格单元格内段落 ID 的二维表（行优先），
    单元格不是恰好一个段落时为 None。解析失败或缺 ID 返回 None。"""
    try:
        root = ET.fromstring(f"<root>{xml_content}</root>")
    except ET.ParseError:
        return None
    out: List[dict] = []
    for child in root:
        if child.tag == "title":
            continue
        if child.tag in ("ul", "ol"):
            for li in child:
                if li.tag != "li" or not li.get("id"):
                    return None
                out.append({"id": li.get("id"), "tag": "li", "cells": None})
            continue
        if not child.get("id"):
            return None
        cells = None
        if child.tag == "table":
            cells = []
            for tr in child.iter("tr"):
                row = []
                for cell in tr:
                    if cell.tag not in ("td", "th"):
                        continue
                    ps = [p for p in cell if p.tag == "p"]
                    row.append(ps[0].get("id") if len(ps) == 1 and len(list(cell)) == 1 else None)
                cells.append(row)
            if any(c is None for r in cells for c in r):
                cells = None
        out.append({"id": child.get("id"), "tag": child.tag, "cells": cells})
    return out


_CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")


def _table_rows(block: str) -> List[List[str]]:
    rows = []
    for line in block.split("\n"):
        s = line.strip()
        if not s or _is_table_sep(s):
            continue
        s = s[1:] if s.startswith("|") else s
        s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
        rows.append([c.strip() for c in _CELL_SPLIT_RE.split(s)])
    return rows


def _table_cell_ops(remote_block: str, local_block: str, cells) -> Optional[List[dict]]:
    """行列数一致时，只替换文字有变化的单元格；否则返回 None（调用方整表替换）。

    ponytail: 增删行列、单元格改成空、单元格里不是单个段落时整表替换（这张表列宽会重置）；
    需要时再按行做插入/删除。"""
    if not cells:
        return None
    r_rows, l_rows = _table_rows(remote_block), _table_rows(local_block)
    shape = [len(r) for r in cells]
    if [len(r) for r in r_rows] != shape or [len(r) for r in l_rows] != shape:
        return None
    ops = []
    for r_row, l_row, id_row in zip(r_rows, l_rows, cells):
        for r_cell, l_cell, cid in zip(r_row, l_row, id_row):
            if comparable(r_cell) == comparable(l_cell):
                continue
            if not l_cell.strip():
                return None
            ops.append({"command": "block_replace", "start": cid, "end": cid, "content": l_cell})
    return ops


def restore_red_spans(remote_md: str, remote_xml: str) -> Optional[str]:
    try:
        root = ET.fromstring(f"<root>{remote_xml}</root>")
    except ET.ParseError:
        return None
    red_texts = ["".join(el.itertext()) for el in root.iter("span")
                 if el.get("text-color", "").lower() == "red"]
    result = remote_md
    for text in dict.fromkeys(red_texts):
        if not text:
            continue
        escaped = _escape_plain(text)
        styled = f'<span text-color="red">{escaped}</span>'
        if styled in result:
            continue
        # 重复文字或跨块格式不能安全推断：让调用方拒绝不确定的 patch。
        if result.count(escaped) != 1 or red_texts.count(text) != 1:
            return None
        result = result.replace(escaped, styled, 1)
    return result


def plan_block_ops(local_lark_md: str, remote_md: str, remote_xml: str) -> Optional[List[dict]]:
    """块级操作列表（从后往前排序）；块数与 XML 对不上返回 None，调用方退回章节级。"""
    remote_md = restore_red_spans(remote_md, remote_xml)
    if remote_md is None:
        return None
    rblocks = remote_blocks(remote_xml)
    if rblocks is None:
        return None
    local = [b for b in split_blocks(local_lark_md) if b.strip()]
    if not rblocks:
        body = "\n\n".join(local)
        return [{"command": "append", "content": body}] if body.strip() else []
    remote = [b for b in split_blocks(strip_title_line(remote_md, xml_title(remote_xml))) if b.strip()]
    if len(remote) != len(rblocks):
        return None
    # 数量相等还要逐块核对类型，防止两处错位凑巧抵消、改到相邻的块
    for b, info in zip(remote, rblocks):
        if info["tag"] not in _KNOWN_TAGS or info["tag"] not in _BLOCK_TAGS[block_kind(b)]:
            return None

    rkeys = [comparable(b) for b in remote]
    lkeys = [comparable(b) for b in local]
    ops: List[dict] = []
    for tag, i1, i2, j1, j2 in reversed(
            difflib.SequenceMatcher(None, rkeys, lkeys, autojunk=False).get_opcodes()):
        if tag == "equal":
            continue
        if tag == "replace" and i2 - i1 == j2 - j1:
            for k in reversed(range(i2 - i1)):
                rb, lb, info = remote[i1 + k], local[j1 + k], rblocks[i1 + k]
                cell_ops = None
                if info["tag"] == "table" and lb.lstrip().startswith("|"):
                    cell_ops = _table_cell_ops(rb, lb, info["cells"])
                ops.extend(cell_ops if cell_ops is not None else [
                    {"command": "block_replace", "start": info["id"], "end": info["id"], "content": lb}])
            continue
        old_ids = [b["id"] for b in rblocks[i1:i2]]
        content = "\n\n".join(local[j1:j2])
        if old_ids and content.strip():
            ops.append({"command": "block_replace", "start": old_ids[0], "end": old_ids[-1],
                        "content": content})
        elif old_ids:
            ops.append({"command": "block_delete", "start": old_ids[0], "end": old_ids[-1]})
        elif content.strip():
            anchor = rblocks[i1 - 1]["id"] if i1 > 0 else "0"
            ops.append({"command": "block_insert_after", "block_id": anchor, "content": content})
    return ops


def plan_section_ops(local_lark_md: str, remote_md: str,
                     remote_xml: str) -> Optional[List[dict]]:
    """生成只改变化章节的操作列表（已按从后往前的执行顺序排好）。

    返回 None 表示远端结构对不上，调用方应整篇覆盖。
    每个操作是 {"command": ..., 其余 lark-cli 参数}，content 为 lark-cli 形态 Markdown。
    """
    remote_md = restore_red_spans(remote_md, remote_xml)
    if remote_md is None:
        return None
    ids = remote_section_ids(remote_xml)
    if ids is None:
        return None
    local_secs = split_sections(local_lark_md)
    # 正文为空：直接追加。注意空文档的 Markdown 导出会把标题写成 `# 标题`，不能拿来对齐
    if not any(sec_ids for sec_ids in ids):
        body = "\n\n".join(s for s in local_secs if s.strip())
        return [{"command": "append", "content": body}] if body.strip() else []
    remote_secs = split_sections(strip_title_line(remote_md, xml_title(remote_xml)))
    if len(remote_secs) != len(ids):
        return None
    # 有文字却没有可定位的块 → 对不上；有块没文字（空段落）可以接受
    for sec, sec_ids in zip(remote_secs, ids):
        if comparable(sec) and not sec_ids:
            return None

    rkeys = [comparable(s) for s in remote_secs]
    lkeys = [comparable(s) for s in local_secs]
    opcodes = difflib.SequenceMatcher(None, rkeys, lkeys, autojunk=False).get_opcodes()

    ops: List[dict] = []
    for tag, i1, i2, j1, j2 in reversed(opcodes):
        if tag == "equal":
            continue
        old_ids = [b for sec in ids[i1:i2] for b in sec]
        content = "\n\n".join(s for s in local_secs[j1:j2] if s.strip())
        if old_ids and content.strip():
            ops.append({"command": "block_replace", "start": old_ids[0],
                        "end": old_ids[-1], "content": content})
        elif old_ids:
            ops.append({"command": "block_delete", "start": old_ids[0], "end": old_ids[-1]})
        elif content.strip():
            anchor = next((ids[k][-1] for k in range(i1 - 1, -1, -1) if ids[k]), "0")
            ops.append({"command": "block_insert_after", "block_id": anchor,
                        "content": content})
    return ops


if __name__ == "__main__":
    # 最小自检：python3 md_compat.py
    src = "# 标题\n\n<id> 与 $1 ==红== [a](./x.md) `<code>`\n"
    lark = to_lark_markdown(src)
    assert "\\<id>" in lark and "\\$1" in lark and 'text-color="red"' in lark, lark
    assert "a (./x.md)" in lark and "`<code>`" in lark, lark
    assert comparable(lark) == comparable('# 标题\n\n<id> 与 \\$1 <span text-color="red">红</span> a (./x.md) `<code>`'), \
        (comparable(lark),)
    print("md_compat self-check ok")
