"""fs-wiki 接入 lark-cli：Markdown 兼容层、章节对比与 lark-cli 封装（不联网）。"""

import json
import os
import stat
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO))

import larkcli  # noqa: E402
import md_compat as mc  # noqa: E402


class ToLarkMarkdownTest(unittest.TestCase):
    def test_escapes_angle_and_dollar_outside_code(self):
        out = mc.to_lark_markdown("标题 <title>[<id>] 价格 $1 `<keep> $x`\n```\n<raw> $y\n```")
        self.assertIn("\\<title>[\\<id>]", out)
        self.assertIn("\\$1", out)
        self.assertIn("`<keep> $x`", out)
        self.assertIn("<raw> $y", out)

    def test_already_escaped_not_doubled(self):
        self.assertEqual(mc.to_lark_markdown("a \\< b"), "a \\< b")

    def test_red_links_images(self):
        out = mc.to_lark_markdown("==红== [相对](./a b.md) [绝对](https://x.cn/中) ![i](p.png)")
        self.assertIn('<span text-color="red">红</span>', out)
        self.assertIn("相对 (./a b.md)", out)
        self.assertIn("[绝对](https://x.cn/%E4%B8%AD)", out)
        self.assertIn("\\[图片: p.png\\]", out)

    def test_title_block_escapes(self):
        self.assertEqual(mc.title_block("a & <b>"), "<title>a &amp; &lt;b&gt;</title>\n\n")


class FromLarkMarkdownTest(unittest.TestCase):
    def test_strip_title_unescape_and_table_sep(self):
        src = "<title>T</title>\n# 一\n价格 \\$1 \\[x\\]\n| a | b |\n|-|-|\n| c\\|d | e |\n```\n\\$keep\n```"
        out = mc.from_lark_markdown(src)
        self.assertTrue(out.startswith("# 一\n"))
        self.assertIn("价格 $1 [x]", out)
        self.assertIn("|---|---|", out)
        self.assertIn("c\\|d", out)
        self.assertIn("\\$keep", out)

    def test_adjacent_tables_stay_separate(self):
        out = mc.from_lark_markdown("| a |\n|-|\n| 1 |\n\n| b |\n|-|\n| 2 |\n> q1\n\n> q2")
        self.assertEqual(out, "| a |\n|---|\n| 1 |\n\n| b |\n|---|\n| 2 |\n\n> q1\n\n> q2\n")

    def test_blank_lines_between_blocks(self):
        out = mc.from_lark_markdown("# 一\n段落\n| a |\n|-|\n| b |\n- x\n  - y\n```\nc\n\nd\n```\n尾")
        self.assertEqual(out, "# 一\n\n段落\n\n| a |\n|---|\n| b |\n\n- x\n  - y\n\n```\nc\n\nd\n```\n\n尾\n")


class ComparableTest(unittest.TestCase):
    def test_roundtrip_equivalents_compare_equal(self):
        local = "# 一\n\n<id> ==红== 价格 $1\n\n| 列A | 列B |\n|---|:---:|\n| a1 | b1 |\n\n* 一级\n    * 二级\n"
        remote_export = '# 一\n<id> <span text-color="red">红</span> 价格 \\$1\n| 列A | 列B |\n|-|-|\n| a1 | b1 |\n- 一级\n\n  - 二级\n'
        self.assertEqual(mc.comparable(mc.to_lark_markdown(local)), mc.comparable(remote_export))

    def test_cell_change_detected(self):
        a = "| a | b |\n|---|---|\n| 1 | 2 |"
        b = "| a | b |\n|---|---|\n| 1 | 3 |"
        self.assertNotEqual(mc.comparable(a), mc.comparable(b))


REMOTE_XML = (
    '<title id="D">T</title><h1 id="h1">A</h1><p id="p1">a1</p>'
    '<h1 id="h2">B</h1><p id="p2">b1</p><ul><li id="l1">x<ul><li id="l2">y</li></ul></li></ul>'
    '<h1 id="h3">C</h1><table id="t1"><tbody><tr><td><p id="c1">c</p></td></tr></tbody></table>'
)
REMOTE_MD = "<title>T</title>\n# A\na1\n# B\nb1\n- x\n\n  - y\n# C\n| c |\n|-|\n"


class PlanSectionOpsTest(unittest.TestCase):
    def test_remote_section_ids(self):
        self.assertEqual(mc.remote_section_ids(REMOTE_XML),
                         [[], ["h1", "p1"], ["h2", "p2", "l1"], ["h3", "t1"]])

    def test_unchanged_produces_no_ops(self):
        local = "# A\n\na1\n\n# B\n\nb1\n\n- x\n  - y\n\n# C\n\n| c |\n|---|\n"
        self.assertEqual(mc.plan_section_ops(mc.to_lark_markdown(local), REMOTE_MD, REMOTE_XML), [])

    def test_one_section_changed_only_replaces_it(self):
        local = "# A\n\na1\n\n# B\n\nb1 改\n\n# C\n\n| c |\n|---|\n"
        ops = mc.plan_section_ops(local, REMOTE_MD, REMOTE_XML)
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0]["command"], "block_replace")
        self.assertEqual((ops[0]["start"], ops[0]["end"]), ("h2", "l1"))
        self.assertIn("b1 改", ops[0]["content"])

    def test_insert_delete_in_reverse_order(self):
        local = "# A\n\na1\n\n# 新\n\n新内容\n\n# B\n\nb1\n\n- x\n  - y\n"
        ops = mc.plan_section_ops(local, REMOTE_MD, REMOTE_XML)
        self.assertEqual([o["command"] for o in ops], ["block_delete", "block_insert_after"])
        self.assertEqual((ops[0]["start"], ops[0]["end"]), ("h3", "t1"))
        self.assertEqual(ops[1]["block_id"], "p1")

    def test_empty_remote_appends(self):
        ops = mc.plan_section_ops("# A\n\na", "<title>T</title>", '<title id="D">T</title>')
        self.assertEqual(ops, [{"command": "append", "content": "# A\n\na"}])

    def test_empty_doc_title_export_still_appends(self):
        ops = mc.plan_section_ops("# A\n\na", "# 文档标题", '<title id="D">文档标题</title>')
        self.assertEqual([o["command"] for o in ops], ["append"])
        self.assertEqual(mc.from_lark_markdown("# 文档标题", "文档标题"), "")
        self.assertEqual(mc.from_lark_markdown("# 文档标题\n正文", "文档标题"), "正文\n")
        # 标题不一致时不能误删正文里的一级标题
        self.assertEqual(mc.from_lark_markdown("# 别的\n正文", "文档标题"), "# 别的\n\n正文\n")

    def test_hash_title_export_aligns(self):
        # 正文从二级标题开始时，导出把文档标题写成 `# 标题` 而不是 <title>（2026-11 真实文档复现）
        xml = ('<title id="D">【AI】标题 $1</title><h2 id="h1">一</h2><p id="p1">a</p>'
               '<h2 id="h2">二</h2><p id="p2">b</p>')
        md = "# 【AI】标题 \\$1\n\n## 一\n\na\n\n## 二\n\nb"
        self.assertEqual(mc.plan_section_ops("## 一\n\na\n\n## 二\n\nb", md, xml), [])
        ops = mc.plan_section_ops("## 一\n\na\n\n## 二\n\nb 改", md, xml)
        self.assertEqual([(o["command"], o["start"]) for o in ops], [("block_replace", "h2")])

    def test_mismatch_returns_none(self):
        # Markdown 有 3 个标题而 XML 只有 1 个顶层标题（例如标题在容器块里）
        self.assertIsNone(mc.plan_section_ops("x", "# A\n# B\n# C", '<h1 id="h">A</h1>'))
        self.assertIsNone(mc.plan_section_ops("x", "# A", "<h1 id='h'>A"))


class LarkCliWrapperTest(unittest.TestCase):
    def _fake_bin(self, d, stdout, stderr="", exit_code=0):
        p = Path(d) / ("lark-cli.cmd" if os.name == "nt" else "lark-cli")
        dump = Path(d) / "env.json"
        p.write_text(textwrap.dedent(f"""\
            #!/usr/bin/env python3
            import json, os, sys
            json.dump({{"argv": sys.argv[1:], "cwd_files": os.listdir("."),
                       "env": {{k: v for k, v in os.environ.items() if k.startswith("LARKSUITE_CLI_")}}}},
                      open({str(dump)!r}, "w"))
            print({stdout!r})
            sys.stderr.write({stderr!r})
            sys.exit({exit_code})
            """), encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        return p, dump

    @unittest.skipIf(os.name == "nt", "fake binary uses a shebang")
    def test_run_injects_env_and_files(self):
        with tempfile.TemporaryDirectory() as d:
            p, dump = self._fake_bin(d, json.dumps({"ok": True, "data": {"document": {"x": 1}}}))
            with mock.patch.dict(os.environ, {"FS_WIKI_LARK_CLI": str(p),
                                              "LARKSUITE_CLI_APP_SECRET": "leak"}):
                data = larkcli.run(["docs", "+fetch"], app_id="cli_x", tenant_token="t-1",
                                   files={"content.md": "hi"})
            self.assertEqual(data, {"document": {"x": 1}})
            seen = json.loads(dump.read_text())
            self.assertEqual(seen["argv"][-2:], ["--as", "bot"])
            self.assertEqual(seen["cwd_files"], ["content.md"])
            self.assertEqual(seen["env"]["LARKSUITE_CLI_TENANT_ACCESS_TOKEN"], "t-1")
            self.assertNotIn("LARKSUITE_CLI_APP_SECRET", seen["env"])

    @unittest.skipIf(os.name == "nt", "fake binary uses a shebang")
    def test_run_raises_on_not_ok(self):
        with tempfile.TemporaryDirectory() as d:
            p, _ = self._fake_bin(d, json.dumps({"ok": False, "error": {"message": "denied"}}))
            with mock.patch.dict(os.environ, {"FS_WIKI_LARK_CLI": str(p)}):
                with self.assertRaisesRegex(larkcli.LarkCliError, "denied"):
                    larkcli.run(["docs", "+update"], app_id="a", tenant_token="t")

    @unittest.skipIf(os.name == "nt", "fake binary uses a shebang")
    def test_run_reads_error_from_stderr(self):
        err = json.dumps({"ok": False, "error": {"type": "authentication", "subtype": "token_invalid",
                                                 "code": 99991668, "message": "Invalid access token"}})
        with tempfile.TemporaryDirectory() as d:
            p, _ = self._fake_bin(d, "", stderr=err, exit_code=3)
            with mock.patch.dict(os.environ, {"FS_WIKI_LARK_CLI": str(p)}):
                with self.assertRaisesRegex(larkcli.LarkCliError, "token_invalid/99991668"):
                    larkcli.run(["docs", "+fetch"], app_id="a", tenant_token="t")

    def test_off_and_missing_are_unavailable(self):
        for v in ("off", "/no/such/lark-cli"):
            with mock.patch.dict(os.environ, {"FS_WIKI_LARK_CLI": v}):
                self.assertFalse(larkcli.available())


if __name__ == "__main__":
    unittest.main()


BLK_XML = (
    '<title id="D">T</title><h2 id="h1">A</h2><p id="p1">a1</p>'
    '<table id="t1"><colgroup><col width="300"/></colgroup><thead><tr><th><p id="c00">k</p></th><th><p id="c01">v</p></th></tr></thead>'
    '<tbody><tr><td><p id="c10">x</p></td><td><p id="c11">1</p></td></tr></tbody></table>'
    '<ul><li id="l1">一级<ul><li id="l2">二级</li></ul></li><li id="l3">第二项</li></ul><p id="p2">尾</p>'
)
BLK_MD = "# T\n\n## A\n\na1\n\n| k | v |\n|-|-|\n| x | 1 |\n\n- 一级\n\n  - 二级\n- 第二项\n\n尾"
BLK_LOCAL = "## A\n\na1\n\n| k | v |\n|---|---|\n| x | 1 |\n\n- 一级\n  - 二级\n- 第二项\n\n尾\n"


class PlanBlockOpsTest(unittest.TestCase):
    def plan(self, local):
        return mc.plan_block_ops(mc.to_lark_markdown(local), BLK_MD, BLK_XML)

    def test_split_blocks(self):
        self.assertEqual(mc.split_blocks("段1\n段1续\n\n- a\n\n  - b\n- c\n\n```\nx\n\ny\n```\n> q"),
                         ["段1\n段1续", "- a\n  - b", "- c", "```\nx\n\ny\n```", "> q"])

    def test_unchanged(self):
        self.assertEqual(self.plan(BLK_LOCAL), [])

    def test_single_paragraph(self):
        ops = self.plan(BLK_LOCAL.replace("a1", "a1 改"))
        self.assertEqual([(o["command"], o["start"], o["end"]) for o in ops], [("block_replace", "p1", "p1")])

    def test_table_cell_only(self):
        ops = self.plan(BLK_LOCAL.replace("| x | 1 |", "| x | 2 |"))
        self.assertEqual([(o["start"], o["content"]) for o in ops], [("c11", "2")])

    def test_table_shape_change_replaces_table(self):
        ops = self.plan(BLK_LOCAL.replace("| x | 1 |", "| x | 1 |\n| y | 2 |"))
        self.assertEqual([(o["command"], o["start"]) for o in ops], [("block_replace", "t1")])

    def test_nested_list_item(self):
        ops = self.plan(BLK_LOCAL.replace("  - 二级", "  - 二级改"))
        self.assertEqual([(o["start"], o["end"]) for o in ops], [("l1", "l1")])

    def test_insert_and_delete(self):
        ops = self.plan(BLK_LOCAL.replace("a1\n", "a1\n\n新段落\n").replace("- 第二项\n", ""))
        self.assertEqual([(o["command"], o.get("start") or o.get("block_id")) for o in ops],
                         [("block_delete", "l3"), ("block_insert_after", "p1")])

    def test_indented_code_stays_in_list_item(self):
        self.assertEqual(mc.split_blocks("- 项\n\n  ```\n  x\n  ```\n- 下一项\n  > 引用"),
                         ["- 项\n  ```\n  x\n  ```", "- 下一项\n  > 引用"])

    def test_type_mismatch_returns_none(self):
        # 数量相等但类型错位（远端第 2 块是表格，本地导出切出的是段落）→ 不做块级对齐
        xml = '<p id="p1">a</p><table id="t1"><tbody><tr><td><p id="c">x</p></td></tr></tbody></table>'
        self.assertIsNone(mc.plan_block_ops("a\n\nb", "a\n\nb", xml))
        self.assertIsNone(mc.plan_block_ops("a", "a", '<callout id="c1"><p>a</p></callout>'))

    def test_count_mismatch_returns_none(self):
        self.assertIsNone(mc.plan_block_ops("x", "a\n\nb", '<p id="p">a</p>'))
