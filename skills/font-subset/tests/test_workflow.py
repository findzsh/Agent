"""最小真实字体 → 分片 → 本机 Chrome；不下载字体，不依赖 CDN。"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.ttLib import TTFont
ROOT = Path(__file__).resolve().parents[1]

class WorkflowTests(unittest.TestCase):
    def test_source_formats_and_unicode_installation_path(self):
        with tempfile.TemporaryDirectory(prefix='字体 空格-') as temp:
            base = Path(temp)
            skill = base / 'skill'
            shutil.copytree(ROOT, skill, ignore=shutil.ignore_patterns('node_modules', '.venv', '__pycache__'))
            for name in ('.venv', 'node_modules'):
                (skill / name).symlink_to(ROOT / name, target_is_directory=True)
            source = base / '测试字体.ttf'
            builder = FontBuilder(1000, isTTF=True)
            names = ['.notdef', 'space', 'A', 'omega']
            builder.setupGlyphOrder(names)
            glyphs = {}
            for name in names:
                pen = TTGlyphPen(None)
                if name != 'space':
                    pen.moveTo((100, 0)); pen.lineTo((300, 700)); pen.lineTo((500, 0)); pen.closePath()
                glyphs[name] = pen.glyph()
            builder.setupGlyf(glyphs)
            builder.setupHorizontalMetrics({name:(600, 0) for name in names})
            builder.setupHorizontalHeader(ascent=800, descent=-200)
            builder.setupCharacterMap({32:'space', 65:'A', 937:'omega'})
            builder.setupNameTable({'familyName':'Fixture', 'styleName':'Regular', 'uniqueFontIdentifier':'Fixture', 'fullName':'Fixture', 'psName':'Fixture'})
            builder.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
            builder.setupPost(); builder.setupMaxp(); builder.save(source)
            otf_builder = FontBuilder(1000, isTTF=False)
            otf_builder.setupGlyphOrder(names)
            otf_builder.setupCharacterMap({32:'space', 65:'A', 937:'omega'})
            charstrings = {}
            for name in names:
                pen = T2CharStringPen(600, None)
                if name != 'space':
                    pen.moveTo((100, 0)); pen.lineTo((300, 700)); pen.lineTo((500, 0)); pen.closePath()
                charstrings[name] = pen.getCharString()
            otf_builder.setupCFF('Fixture', {'FullName':'Fixture', 'FamilyName':'Fixture', 'Weight':'Regular'}, charstrings, {})
            otf_builder.setupHorizontalMetrics({name:(600, 0) for name in names})
            otf_builder.setupHorizontalHeader(ascent=800, descent=-200)
            otf_builder.setupNameTable({'familyName':'Fixture', 'styleName':'Regular', 'uniqueFontIdentifier':'Fixture', 'fullName':'Fixture', 'psName':'Fixture'})
            otf_builder.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
            otf_builder.setupPost()
            otf_builder.save(base/'测试字体.otf')
            for extension in ('ttf', 'otf', 'woff', 'woff2'):
                with self.subTest(extension=extension):
                    font_path = base / f'测试字体.{extension}'
                    if extension not in ('ttf', 'otf'):
                        font = TTFont(source); font.flavor = extension; font.save(font_path); font.close()
                    output = base / ('out-' + extension)
                    split = subprocess.run([sys.executable, str(skill/'scripts/font_subset.py'), str(font_path), '--shards', 'latin-rest', '--prefix', 'fixture', '--out', str(output), '--css-family', 'Fixture'], capture_output=True, text=True, timeout=30)
                    self.assertEqual(split.returncode, 0, split.stdout + split.stderr)
                    browser = subprocess.run(['node', str(skill/'scripts/browser_check.mjs'), '--font', str(font_path), '--css', str(output/'fonts-sharded.css'), '--per-shard', '10'], capture_output=True, text=True, timeout=30)
                    self.assertEqual(browser.returncode, 0, browser.stdout + browser.stderr)
                    self.assertIn('浏览器比对通过', browser.stdout)
                    self.assertIn('__FullFont:loaded', browser.stdout)
