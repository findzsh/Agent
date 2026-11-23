"""独立分发时的默认目标与标题行为。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wiki

class PortabilityTests(unittest.TestCase):
    def test_missing_parent_stops(self):
        with patch.object(wiki, "DEFAULT_PARENT_NODE_TOKEN", ""):
            with self.assertRaises(SystemExit):
                wiki.parse_parent(None)

    def test_configured_parent_url(self):
        with patch.object(wiki, "DEFAULT_PARENT_NODE_TOKEN", "https://example.feishu.cn/wiki/abc123"):
            self.assertEqual(wiki.parse_parent(None), (None, "abc123"))

    def test_explicit_node_needs_no_parent(self):
        args = SimpleNamespace(parent=None, node_token="https://example.feishu.cn/wiki/abc123")
        with patch.object(wiki, "DEFAULT_PARENT_NODE_TOKEN", ""), patch.object(wiki, "resolve_node", return_value={"node_token": "abc123"}) as resolve:
            self.assertEqual(wiki.resolve_target("fake", args), {"node_token": "abc123"})
            resolve.assert_called_once_with("fake", "abc123")

    def test_title_preserved(self):
        self.assertEqual(wiki._ai_prefixed("开发说明", False), "开发说明")
