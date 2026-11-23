#!/usr/bin/env python3
"""
字体按 unicode-range 分片工具（附带「不丢字」校验）。font-subset skill 的核心脚本。

分片范围来源（--shards）：
  cjk         预置的中日文 9 片（presets/cjk-shards.json，按命中概率从高到低）：
                latin / cjk-lv1（GB2312 一级）/ cjk-lv2（二级）/ cjk-b1~b3（基本区非 GB2312）/
                cjk-extA / cjk-compat（兼容 + 扩展 B 及以上）/ cjk-misc（假名、注音、部首、CJK 符号）
              字体族独有的分片写在 families.<字体族>.extraShards（如 NotoSansJP 的 cjk-extG），用 --family 追加
  latin-rest  拉丁字体两片，按源字体 cmap 自动生成：
                latin = Google Fonts latin 子集范围（原样）
                rest  = 源字体 cmap − latin，合并成连续区间，只列字体实际有的字
              rest 不能写成覆盖整个 Unicode 的大范围，否则页面上的中文等字符会误触发下载
  <路径>       自定义 JSON：{"shardOrder": [...], "shards": {名: "U+xxxx-yyyy,..."}, "families": {...}}

不丢字校验（任一项不通过即退出码 1，输出目录不写入任何文件）：
  1. 源字体每个字符都落在某个分片范围内
  2. 分片范围两两不重叠
  3. 每个分片文件的字符集 == 源字体字符集 ∩ 该片范围（不多不少）
  4. 每个字符在分片里的字形轮廓（组件展开后）与步进宽度和源字体一致；
     可变字体在每个轴的最小值、默认值、最大值处都比对一次
  5. 可变字体的轴定义（fvar）与源字体一致

产物（全部校验通过后才写入 --out）：
  <前缀>-<分片>.woff2、manifest.json、shards.json（本次实际使用的分片配置，可拷进项目复用）；
  给了 --css-family 时另产出 fonts-sharded.css。源字体在某片范围内没有字符时不生成该片，manifest 记为 skipped。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from itertools import combinations
from pathlib import Path

from fontTools import subset
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont

SKILL_ROOT = Path(__file__).resolve().parent.parent
PRESET_CJK = SKILL_ROOT / "presets/cjk-shards.json"
# Google Fonts 的 latin 子集范围（与 fonts.googleapis.com 下发的 unicode-range 一致）
GOOGLE_LATIN = (
    "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,"
    "U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD"
)


def parse_ranges(text: str) -> set[int]:
    """把 'U+0041-005A,U+4E00' 写法解析成码点集合。"""
    cps: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        start, _, end = part[2:].partition("-")
        cps.update(range(int(start, 16), int(end or start, 16) + 1))
    return cps


def format_ranges(cps: set[int]) -> str:
    """码点集合 → 合并连续区间的 unicode-range 文本。"""
    parts, items = [], sorted(cps)
    i = 0
    while i < len(items):
        j = i
        while j + 1 < len(items) and items[j + 1] == items[j] + 1:
            j += 1
        parts.append(f"U+{items[i]:04X}" if i == j else f"U+{items[i]:04X}-{items[j]:04X}")
        i = j + 1
    return ",".join(parts)


def latin_rest_config(cmap: set[int]) -> dict:
    """按源字体 cmap 生成 latin / rest 两片配置；源字体没有 latin 范围外的字时只有 latin 一片。"""
    rest = cmap - parse_ranges(GOOGLE_LATIN)
    shards = {"latin": GOOGLE_LATIN}
    if rest:
        shards["rest"] = format_ranges(rest)
    return {"shardOrder": list(shards), "shards": shards}


def resolve_config(spec: str, cmap: set[int]) -> dict:
    if spec == "latin-rest":
        return latin_rest_config(cmap)
    path = PRESET_CJK if spec == "cjk" else Path(spec)
    if not path.is_file():
        sys.exit(f"分片配置不存在：{spec}（可选 cjk / latin-rest / JSON 文件路径）")
    return json.loads(path.read_text(encoding="utf-8"))


def load_shards(config: dict, family: str | None = None) -> list[tuple[str, str, set[int]]]:
    """返回 [(分片名, 原始范围文本, 码点集合)]：公共 shardOrder，再加该字体族的 extraShards。"""
    names = list(config["shardOrder"])
    families = config.get("families", {})
    if family:
        if family not in families:
            sys.exit(f"分片配置中没有字体族 {family}，可选：{list(families)}")
        names += families[family].get("extraShards", [])
    return [(name, config["shards"][name], parse_ranges(config["shards"][name])) for name in names]


def check_plan(cmap: set[int], shards: list[tuple[str, str, set[int]]]) -> list[str]:
    """校验 1、2：范围覆盖源字体全部字符，且两两不重叠。"""
    errors = []
    for (a, _, ra), (b, _, rb) in combinations(shards, 2):
        overlap = ra & rb
        if overlap:
            errors.append(f"分片范围重叠 {a} / {b}：{len(overlap)} 个码点")
    covered = set().union(*(r for _, _, r in shards))
    missing = sorted(cmap - covered)
    if missing:
        sample = ", ".join(f"U+{c:04X}" for c in missing[:20])
        errors.append(
            f"{len(missing)} 个字符不在任何分片范围内（会丢字）：{sample}"
            + (" …" if len(missing) > 20 else "")
            + "\n    需先扩大对应分片的范围，或给该字体族加 extraShards"
        )
    return errors


def make_shard(src: Path, out: Path, cps: set[int]) -> None:
    """生成一个分片：保留全部 OpenType 特性，去掉 hinting。"""
    opts = subset.Options()
    opts.flavor = "woff2"
    opts.layout_features = ["*"]  # 保留全部 OpenType 特性（竖排、本地化字形、连字、kerning 等）
    opts.hinting = False
    opts.desubroutinize = True
    opts.drop_tables += ["DSIG"]
    font = subset.load_font(str(src), opts)
    subsetter = subset.Subsetter(opts)
    subsetter.populate(unicodes=cps)
    subsetter.subset(font)
    subset.save_font(font, str(out), opts)
    font.close()


def axis_locations(font: TTFont) -> list[dict[str, float] | None]:
    """静态字体只比对默认字形；可变字体比对每个轴的最小/默认/最大值。"""
    if "fvar" not in font:
        return [None]
    locs: list[dict[str, float] | None] = [None]
    for axis in font["fvar"].axes:
        for value in (axis.minValue, axis.maxValue):
            if value != axis.defaultValue:
                locs.append({axis.axisTag: value})
    return locs


def glyph_signature(glyph_set, name: str):
    pen = DecomposingRecordingPen(glyph_set)
    glyph_set[name].draw(pen)
    return pen.value, glyph_set[name].width


def verify_shard(src_font: TTFont, out: Path, expected: set[int]) -> list[str]:
    """校验 3、4、5：字符集、字形轮廓与步进宽度、可变轴。"""
    errors = []
    shard = TTFont(str(out))
    shard_cmap = shard.getBestCmap()
    src_cmap = src_font.getBestCmap()
    lost = expected - set(shard_cmap)
    extra = set(shard_cmap) - expected
    if lost:
        errors.append(f"{out.name} 缺少 {len(lost)} 个字符：" + ", ".join(f"U+{c:04X}" for c in sorted(lost)[:20]))
    if extra:
        errors.append(f"{out.name} 多出 {len(extra)} 个范围外字符")
    if "fvar" in src_font:
        src_axes = [(a.axisTag, a.minValue, a.defaultValue, a.maxValue) for a in src_font["fvar"].axes]
        out_axes = [(a.axisTag, a.minValue, a.defaultValue, a.maxValue) for a in shard["fvar"].axes] if "fvar" in shard else []
        if src_axes != out_axes:
            errors.append(f"{out.name} 可变轴不一致：{out_axes} != {src_axes}")
    for loc in axis_locations(src_font):
        src_gs = src_font.getGlyphSet(location=loc) if loc else src_font.getGlyphSet()
        out_gs = shard.getGlyphSet(location=loc) if loc else shard.getGlyphSet()
        diff = [
            cp
            for cp in sorted(expected & set(shard_cmap))
            if glyph_signature(src_gs, src_cmap[cp]) != glyph_signature(out_gs, shard_cmap[cp])
        ]
        if diff:
            errors.append(
                f"{out.name} 在 {loc or '默认值'} 处有 {len(diff)} 个字形与源字体不一致："
                + ", ".join(f"U+{c:04X}" for c in diff[:20])
            )
    shard.close()
    return errors


def write_css(path: Path, args, manifest: list[dict], is_variable: bool) -> None:
    fmt = "woff2-variations" if is_variable else "woff2"
    lines = [
        "/**",
        f" * {args.css_family} 分片声明 —— 由 font-subset 生成，勿手改。",
        " * unicode-range 让浏览器只下载页面实际命中的分片。",
        " */",
        "",
    ]
    for item in manifest:
        if item.get("skipped"):
            continue
        lines += [
            f"/* {args.css_family} {item['shard']} — {item['bytes'] / 1024:.0f}KB，{item['chars']} 字 */",
            "@font-face {",
            f"\tfont-family: {args.css_family};",
            f"\tfont-style: {args.css_style};",
            f"\tfont-weight: {args.css_weight};",
            "\tfont-display: swap;",
            f"\tsrc: url('{args.cdn_base.rstrip('/')}/{item['file']}') format('{fmt}');",
            f"\tunicode-range: {item['range']};",
            "}",
            "",
        ]
    path.write_text("\n".join(lines), encoding="utf-8")


def fail(title: str, errors: list[str]) -> int:
    print(f"\n{title}：")
    for e in errors:
        print("  ✗", e)
    print("未写入任何产物。")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="字体按 unicode-range 分片并校验不丢字")
    parser.add_argument("src", type=Path, help="源字体（ttf / otf / woff / woff2）")
    parser.add_argument("--prefix", required=True, help="产物文件名前缀，如 NotoSansJP-wght、Inter-opsz-wght")
    parser.add_argument("--out", required=True, type=Path, help="输出目录")
    parser.add_argument("--shards", default="cjk", help="分片配置：cjk（默认）/ latin-rest / JSON 文件路径")
    parser.add_argument("--family", help="分片配置 families 中的字体族名，用于追加它的 extraShards（如 NotoSansJP）")
    parser.add_argument("--css-family", help="生成 CSS 时的 font-family；不给则不产出 CSS")
    parser.add_argument("--css-weight", default="400", help='生成 CSS 时的 font-weight，可变字体如 "100 900"')
    parser.add_argument("--css-style", default="normal", help="生成 CSS 时的 font-style")
    parser.add_argument("--cdn-base", default="{CDN_BASE}", help="生成 CSS 时分片文件所在目录的 URL")
    args = parser.parse_args()

    src_font = TTFont(str(args.src))
    cmap = set(src_font.getBestCmap())
    is_variable = "fvar" in src_font
    config = resolve_config(args.shards, cmap)
    shards = load_shards(config, args.family)
    print(f"源字体 {args.src.name}：{len(cmap)} 字，{'可变字体' if is_variable else '静态字体'}，{args.src.stat().st_size / 1048576:.2f}MB")
    print(f"分片配置：{args.shards}（{', '.join(n for n, _, _ in shards)}）")

    errors = check_plan(cmap, shards)
    if errors:
        return fail("分片规划校验未通过", errors)

    with tempfile.TemporaryDirectory(prefix="font-subset-") as tmp:
        work = Path(tmp)
        manifest = []
        for name, range_text, cps in shards:
            expected = cmap & cps
            file = f"{args.prefix}-{name}.woff2"
            if not expected:
                manifest.append({"shard": name, "file": file, "skipped": True})
                print(f"  {name:<11} 跳过（源字体在该范围内没有字符）")
                continue
            out = work / file
            make_shard(args.src, out, expected)
            shard_errors = verify_shard(src_font, out, expected)
            errors += shard_errors
            size = out.stat().st_size
            manifest.append({"shard": name, "file": file, "bytes": size, "chars": len(expected), "range": range_text})
            print(f"  {name:<11} {len(expected):>6} 字 {size / 1024:8.0f}KB  {'✗' if shard_errors else '✓'}")

        total_chars = sum(m.get("chars", 0) for m in manifest)
        if total_chars != len(cmap):
            errors.append(f"分片字数合计 {total_chars} != 源字体 {len(cmap)}")
        if errors:
            return fail("不丢字校验未通过", errors)

        # 全部通过后才写入输出目录
        (work / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        (work / "shards.json").write_text(json.dumps(config, indent="\t", ensure_ascii=False) + "\n", encoding="utf-8")
        if args.css_family:
            write_css(work / "fonts-sharded.css", args, manifest, is_variable)
        args.out.mkdir(parents=True, exist_ok=True)
        for f in work.iterdir():
            shutil.copy2(f, args.out / f.name)

    total = sum(m.get("bytes", 0) for m in manifest)
    print(
        f"\n校验通过：{len(cmap)} 字全部落入分片，字形与源字体一致。"
        f"分片合计 {total / 1048576:.2f}MB（源文件 {args.src.stat().st_size / 1048576:.2f}MB），产物在 {args.out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
