"""Unit tests for skills/fs-wiki/wiki.py md_to_blocks / _parse_inline / append_blocks."""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve()
_REPO = _HERE.parent.parent



def _load_wiki():
    """Import skills/fs-wiki/wiki.py as a module without going through __init__ machinery."""
    wiki_path = _REPO / "wiki.py"
    spec = importlib.util.spec_from_file_location("wiki_under_test", str(wiki_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wiki = _load_wiki()


def _runs(elements):
    """Concat all text_run content from an elements list."""
    return "".join((e.get("text_run", {}).get("content") or "") for e in elements)


def _by_id(blocks):
    return {b["block_id"]: b for b in blocks}


def _is_temp_id(s):
    return bool(re.fullmatch(r"b\d{4}", s))


class TestParseInline(unittest.TestCase):
    def test_plain_text(self):
        els = wiki._parse_inline("hello world")
        self.assertEqual(_runs(els), "hello world")
        self.assertEqual(els[0]["text_run"]["text_element_style"], {})

    def test_bold(self):
        els = wiki._parse_inline("be **bold** now")
        self.assertEqual(_runs(els), "be bold now")
        # the bold span carries style.bold=True
        bolds = [e for e in els if e["text_run"]["text_element_style"].get("bold")]
        self.assertEqual(len(bolds), 1)
        self.assertEqual(bolds[0]["text_run"]["content"], "bold")

    def test_italic(self):
        els = wiki._parse_inline("an *emphasized* word")
        italics = [e for e in els if e["text_run"]["text_element_style"].get("italic")]
        self.assertEqual(len(italics), 1)
        self.assertEqual(italics[0]["text_run"]["content"], "emphasized")

    def test_inline_code(self):
        els = wiki._parse_inline("call `foo()` here")
        codes = [e for e in els if e["text_run"]["text_element_style"].get("inline_code")]
        self.assertEqual(len(codes), 1)
        self.assertEqual(codes[0]["text_run"]["content"], "foo()")

    def test_link(self):
        els = wiki._parse_inline("see [docs](https://example.com) please")
        links = [e for e in els if e["text_run"]["text_element_style"].get("link")]
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["text_run"]["content"], "docs")
        self.assertEqual(links[0]["text_run"]["text_element_style"]["link"], {"url": "https://example.com"})

    def test_mixed(self):
        els = wiki._parse_inline("**bold** then *italic* with `code` and [link](http://x)")
        self.assertEqual(_runs(els), "bold then italic with code and link")


class TestMdToBlocksBasic(unittest.TestCase):
    """锁住改动前的 7 类 block 输出形态,防止回归。"""

    def test_text_paragraph(self):
        blocks = wiki.md_to_blocks("hello world")
        self.assertEqual(len(blocks), 1)
        b = blocks[0]
        self.assertTrue(_is_temp_id(b["block_id"]))
        self.assertEqual(b["block_type"], wiki.BTYPE_TEXT)
        self.assertEqual(_runs(b["text"]["elements"]), "hello world")

    def test_headings_1_to_6(self):
        md = "\n".join(f"{'#' * lvl} h{lvl}" for lvl in range(1, 7))
        blocks = wiki.md_to_blocks(md)
        self.assertEqual(len(blocks), 6)
        for lvl, b in enumerate(blocks, start=1):
            self.assertEqual(b["block_type"], wiki.BTYPE_HEADING[lvl])
            key = f"heading{lvl}"
            self.assertEqual(_runs(b[key]["elements"]), f"h{lvl}")

    def test_bullet_flat(self):
        blocks = wiki.md_to_blocks("- a\n- b\n- c")
        self.assertEqual(len(blocks), 3)
        for b in blocks:
            self.assertEqual(b["block_type"], wiki.BTYPE_BULLET)

    def test_ordered_flat(self):
        blocks = wiki.md_to_blocks("1. a\n2. b\n3. c")
        self.assertEqual(len(blocks), 3)
        for b in blocks:
            self.assertEqual(b["block_type"], wiki.BTYPE_ORDERED)

    def test_code(self):
        md = "```python\nprint('hi')\n```"
        blocks = wiki.md_to_blocks(md)
        self.assertEqual(len(blocks), 1)
        b = blocks[0]
        self.assertEqual(b["block_type"], wiki.BTYPE_CODE)
        self.assertEqual(_runs(b["code"]["elements"]), "print('hi')")
        self.assertEqual(b["code"]["style"]["language"], wiki.LANG_MAP["python"])
        self.assertTrue(b["code"]["style"]["wrap"])

    def test_quote(self):
        blocks = wiki.md_to_blocks("> quoted")
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["block_type"], wiki.BTYPE_QUOTE)
        self.assertEqual(_runs(blocks[0]["quote"]["elements"]), "quoted")

    def test_divider(self):
        blocks = wiki.md_to_blocks("foo\n\n---\n\nbar")
        types = [b["block_type"] for b in blocks]
        self.assertEqual(types, [wiki.BTYPE_TEXT, wiki.BTYPE_DIVIDER, wiki.BTYPE_TEXT])

    def test_block_ids_unique_and_formatted(self):
        blocks = wiki.md_to_blocks("# h\nparagraph\n- bullet")
        ids = [b["block_id"] for b in blocks]
        self.assertEqual(len(ids), len(set(ids)))
        for bid in ids:
            self.assertTrue(_is_temp_id(bid), f"unexpected id format {bid!r}")


# === Tests below cover features that will be added by T1 — 暂时 skip,
#     待对应步骤实现后取消 skip。===


@unittest.skipUnless(
    hasattr(wiki, "BTYPE_TABLE"),
    "table 支持尚未实现 (step 6)"
)
class TestNestedList(unittest.TestCase):
    def test_two_level_nesting(self):
        blocks = wiki.md_to_blocks("- a\n  - a.1\n  - a.2\n- b")
        # 4 个 bullet 都生成,但顶层只有 a 和 b
        bullets = [b for b in blocks if b["block_type"] == wiki.BTYPE_BULLET]
        self.assertEqual(len(bullets), 4)

        by_text = {_runs(b["bullet"]["elements"]): b for b in bullets}
        a = by_text["a"]
        b = by_text["b"]
        a1 = by_text["a.1"]
        a2 = by_text["a.2"]

        # a 的 children 包含 a.1 和 a.2 的 block_id
        self.assertIn(a1["block_id"], a.get("children", []))
        self.assertIn(a2["block_id"], a.get("children", []))
        self.assertEqual(b.get("children", []), [])
        # a.1 / a.2 自身 children 为空
        self.assertEqual(a1.get("children", []), [])
        self.assertEqual(a2.get("children", []), [])

    def test_deep_nesting_capped_at_5(self):
        # 6 层嵌套,第 6 层应该降级到第 5 层下(不再继续深)
        md = "\n".join(f"{'  ' * i}- L{i}" for i in range(6))
        blocks = wiki.md_to_blocks(md)
        bullets = [b for b in blocks if b["block_type"] == wiki.BTYPE_BULLET]
        self.assertEqual(len(bullets), 6)
        # 找 L5(最深),它的父应该是 L4 而不是不存在的"L5 之父"
        by_text = {_runs(b["bullet"]["elements"]): b for b in bullets}
        # L4 应该 children 包含 L5
        l4 = by_text["L4"]
        l5 = by_text["L5"]
        self.assertIn(l5["block_id"], l4.get("children", []))


@unittest.skipUnless(
    hasattr(wiki, "BTYPE_TABLE"),
    "table 支持尚未实现 (step 6)"
)
class TestTable(unittest.TestCase):
    def test_simple_2x2(self):
        md = "| a | b |\n|---|---|\n| 1 | 2 |"
        blocks = wiki.md_to_blocks(md)
        tables = [b for b in blocks if b["block_type"] == wiki.BTYPE_TABLE]
        cells = [b for b in blocks if b["block_type"] == wiki.BTYPE_TABLE_CELL]
        texts = [b for b in blocks if b["block_type"] == wiki.BTYPE_TEXT]
        self.assertEqual(len(tables), 1)
        self.assertEqual(len(cells), 4)   # 2x2 = 4
        self.assertEqual(len(texts), 4)   # 每 cell 1 个 text 子块

        table = tables[0]
        self.assertEqual(table["table"]["property"]["row_size"], 2)
        self.assertEqual(table["table"]["property"]["column_size"], 2)
        self.assertEqual(len(table["children"]), 4)

        # 验证 cell.children 指向 text block
        by_id = _by_id(blocks)
        for cell in cells:
            self.assertEqual(len(cell["children"]), 1)
            inner = by_id[cell["children"][0]]
            self.assertEqual(inner["block_type"], wiki.BTYPE_TEXT)

    def test_empty_cell(self):
        md = "| a | b |\n|---|---|\n| 1 |   |"
        blocks = wiki.md_to_blocks(md)
        cells = [b for b in blocks if b["block_type"] == wiki.BTYPE_TABLE_CELL]
        self.assertEqual(len(cells), 4)
        # 找到对应空 cell 的内 text block,内容为空
        by_id = _by_id(blocks)
        cell_inner_contents = []
        for cell in cells:
            inner = by_id[cell["children"][0]]
            cell_inner_contents.append(_runs(inner["text"]["elements"]))
        self.assertIn("", cell_inner_contents)

    def test_alignment_dashes(self):
        # 对齐符 `:---:` `---:` `:---` 都应该识别为表格
        md = "| a | b | c |\n|:---|:---:|---:|\n| 1 | 2 | 3 |"
        blocks = wiki.md_to_blocks(md)
        tables = [b for b in blocks if b["block_type"] == wiki.BTYPE_TABLE]
        self.assertEqual(len(tables), 1)
        self.assertEqual(tables[0]["table"]["property"]["column_size"], 3)


@unittest.skipUnless(
    hasattr(wiki, "_INLINE_IMAGE_PREFIX"),
    "行内图片降级尚未实现 (step 7)"
)
class TestInlineImage(unittest.TestCase):
    def test_image_degraded_to_text(self):
        els = wiki._parse_inline("see ![logo](http://x/y.png) here")
        # 应该出现 "[图片: http://x/y.png]" 占位
        full = _runs(els)
        self.assertIn("[图片: http://x/y.png]", full)
        # 不应该被解释成 link(没有 link 样式)
        for e in els:
            link = e.get("text_run", {}).get("text_element_style", {}).get("link")
            if link:
                self.assertNotEqual(link.get("url"), "http://x/y.png")


class TestAppendBlocksChildrenId(unittest.TestCase):
    """单测 append_blocks 的 children_id 计算:只装顶层(没被任何 block.children 引用的)。
    不实际发 HTTP,通过 monkeypatch wiki.http。"""

    def setUp(self):
        self._captured = {}
        original_http = wiki.http
        original_tat = getattr(wiki, "tenant_access_token", None)

        def fake_http(method, url, **kwargs):
            self._captured["method"] = method
            self._captured["url"] = url
            self._captured["body"] = kwargs.get("body")
            return {"code": 0, "data": {}}

        wiki.http = fake_http
        self.addCleanup(lambda: setattr(wiki, "http", original_http))

    def test_flat_blocks_all_top_level(self):
        descendants = [
            {"block_id": "b0001", "block_type": 2, "text": {"elements": [], "style": {}}, "children": []},
            {"block_id": "b0002", "block_type": 2, "text": {"elements": [], "style": {}}, "children": []},
        ]
        wiki.append_blocks("fake_token", "doc_x", "doc_x", descendants)
        body = self._captured["body"]
        self.assertEqual(sorted(body["children_id"]), ["b0001", "b0002"])

    def test_nested_only_top_level_in_children_id(self):
        descendants = [
            {"block_id": "p1",  "block_type": 12, "bullet": {"elements": [], "style": {}}, "children": ["c1", "c2"]},
            {"block_id": "c1",  "block_type": 12, "bullet": {"elements": [], "style": {}}, "children": []},
            {"block_id": "c2",  "block_type": 12, "bullet": {"elements": [], "style": {}}, "children": []},
            {"block_id": "p2",  "block_type": 12, "bullet": {"elements": [], "style": {}}, "children": []},
        ]
        wiki.append_blocks("fake_token", "doc_x", "doc_x", descendants)
        body = self._captured["body"]
        # c1 / c2 是 p1 的子,不应该在 children_id;p1 和 p2 是顶层
        self.assertEqual(sorted(body["children_id"]), ["p1", "p2"])

    def test_legacy_blocks_without_children_field(self):
        # 旧的 block(没有 children 字段)应该被视为顶层
        descendants = [
            {"block_id": "b0001", "block_type": 2, "text": {"elements": [], "style": {}}},
            {"block_id": "b0002", "block_type": 2, "text": {"elements": [], "style": {}}},
        ]
        wiki.append_blocks("fake_token", "doc_x", "doc_x", descendants)
        body = self._captured["body"]
        self.assertEqual(sorted(body["children_id"]), ["b0001", "b0002"])


if __name__ == "__main__":
    unittest.main()


class BatchDescendantsTest(unittest.TestCase):
    def test_batches_keep_subtrees_and_limit(self):
        rows = "\n".join(f"| a{i} | b{i} |" for i in range(150))
        md = f"| 列A | 列B |\n|---|---|\n{rows}\n\n" + "\n\n".join(f"段落 {i}" for i in range(900))
        blocks = wiki.md_to_blocks(md)
        batches = wiki.batch_descendants(blocks)
        self.assertGreaterEqual(len(batches), 2)
        self.assertTrue(all(len(b) <= wiki.DESCENDANT_LIMIT for b in batches))
        self.assertEqual(sum(len(b) for b in batches), len(blocks))
        for batch in batches:
            ids = {b["block_id"] for b in batch}
            for b in batch:
                for c in b.get("children") or []:
                    self.assertIn(c, ids)

    def test_single_oversized_block_raises(self):
        rows = "\n".join(f"| a{i} | b{i} |" for i in range(300))
        with self.assertRaisesRegex(ValueError, "超过飞书单次写入上限"):
            wiki.batch_descendants(wiki.md_to_blocks(f"| 列A | 列B |\n|---|---|\n{rows}"))
