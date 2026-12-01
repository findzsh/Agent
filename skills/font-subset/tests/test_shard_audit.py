"""体检字形比较的回归，模拟实例宽度与轴交互。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from shard_audit import compare_glyphs, locations

class Glyph:
    def __init__(self, width):
        self.width = width
    def draw(self, pen):
        pen.moveTo((0, 0))
        pen.lineTo((10, 10))
        pen.endPath()

class Font(dict):
    def __init__(self, axes=(), width=lambda loc: 600):
        super().__init__()
        if axes:
            self['fvar'] = SimpleNamespace(axes=[SimpleNamespace(axisTag=tag, minValue=0, defaultValue=0.5, maxValue=1) for tag in axes])
        self.width = width
    def getBestCmap(self):
        return {65: 'A'}
    def getGlyphSet(self, location=None):
        return {'A': Glyph(self.width(location or {}))}

class AuditTests(unittest.TestCase):
    def test_equal_fonts_pass(self):
        self.assertEqual(compare_glyphs(Font(), Font(), {65}, '分片'), [])
    def test_width_only_change_in_shard_and_full(self):
        for label in ('分片', '整文件'):
            problems = compare_glyphs(Font(), Font(width=lambda loc: 700), {65}, label)
            self.assertIn('宽度差异', problems[0])
            self.assertIn('源=600 实际=700', problems[0])
    def test_single_axis_extreme_detects_interaction(self):
        source = Font(('wght', 'wdth'))
        target = Font(('wght', 'wdth'), width=lambda loc: 700 if loc == {'wght': 1} else 600)
        self.assertIn({'wght': 1}, locations(source))
        self.assertTrue(compare_glyphs(source, target, {65}, '分片'))
    def test_missing_or_changed_axis_fails(self):
        source = Font(('wght',))
        target = Font(('wght',))
        target['fvar'].axes[0].maxValue = 2
        for candidate in (Font(), target):
            self.assertIn('轴定义差异', compare_glyphs(source, candidate, {65}, '分片')[0])
