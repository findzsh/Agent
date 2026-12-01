"""已有分片的全量体检：对照原始字体，按「运行时声明的 unicode-range」检查分片能否正确显示。

与 font_subset.py 的校验互补：font_subset 只校验它自己这次切出的产物；本脚本检查的是
「线上实际声明的范围 + 实际部署的文件」这一组合，能发现文件与声明不同源、跨片拆散组合符号等问题。

检查项：
  1. 丢字：源字体（或 intended_range 内）的字，必须在某片的声明范围内、且该片文件里确实有
  2. 字形：每片里的字与源字体轮廓、步进宽度一致；可变字体在默认值、各轴最小值、各轴最大值处各比一次
  3. 度量：unitsPerEm、hhea / OS/2 上下高度、行间距、USE_TYPO_METRICS 与源字体一致
  4. 特性：源字体的 GSUB / GPOS 特性，至少有一片保留
  5. 跨片拆散：基字母与组合附加符号没有任何一片同时覆盖、且不能合成预组合字符时，浏览器会把整组交给别的字体
     （只报常见文字组合：拉丁/IPA、希腊/西里尔、注音、假名、阿拉伯/希伯来）；跨片连字只计数不判失败
  6. 整文件（可选 full）：与源字体丢字、字形是否一致

用法：
  python shard_audit.py tasks.json [--report-dir DIR] [--jobs 6]

tasks.json：
  [{"name": "Inter", "src": "Inter.ttf", "full": "Inter[opsz,wght].woff2",
    "intended_range": "U+0041-005A,...",      // 可选：只要求这些字可达（截取了部分字符的字体）
    "shards": [{"file": "Inter-latin.woff2", "range": "U+0000-00FF,..."}, ...]}]

退出码：任一任务有 1/2/3/5 类问题或文件缺失为 1，否则为 0。
"""
from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont


def parse_range(s: str) -> set[int]:
    out: set[int] = set()
    for p in s.replace("\n", "").split(","):
        p = p.strip()
        if not p:
            continue
        a, _, b = p[2:].partition("-")
        out |= set(range(int(a, 16), int(b or a, 16) + 1))
    return out


def locations(font: TTFont):
    if "fvar" not in font:
        return [None]
    axes = font["fvar"].axes
    result = [None]
    for axis in axes:
        for value in (axis.minValue, axis.maxValue):
            if value != axis.defaultValue:
                result.append({axis.axisTag: value})
    for location in ({a.axisTag: a.minValue for a in axes}, {a.axisTag: a.maxValue for a in axes}):
        if location not in result:
            result.append(location)
    return result


def drawing(gs, name):
    pen = DecomposingRecordingPen(gs)
    gs[name].draw(pen)
    return pen.value


def compare_glyphs(src, candidate, codepoints, label):
    """分片与整文件共享轮廓、实例宽度和可变轴检查。"""
    def axes(font):
        return [(a.axisTag, a.minValue, a.defaultValue, a.maxValue)
                for a in font["fvar"].axes] if "fvar" in font else []

    problems = []
    if axes(src) != axes(candidate):
        return [f"{label} 轴定义差异：源 {axes(src)}，实际 {axes(candidate)}"]
    source_cmap = src.getBestCmap()
    target_cmap = candidate.getBestCmap()
    counts = {"轮廓": 0, "宽度": 0}
    samples = {"轮廓": [], "宽度": []}
    for location in locations(src):
        source_set = src.getGlyphSet(location=location)
        target_set = candidate.getGlyphSet(location=location)
        for cp in sorted(set(codepoints) & set(source_cmap) & set(target_cmap)):
            source_name, target_name = source_cmap[cp], target_cmap[cp]
            source_outline = drawing(source_set, source_name)
            target_outline = drawing(target_set, target_name)
            source_width = source_set[source_name].width
            target_width = target_set[target_name].width
            differences = {"轮廓": source_outline != target_outline,
                           "宽度": source_width != target_width}
            for kind, differs in differences.items():
                if differs:
                    counts[kind] += 1
                    if len(samples[kind]) < 10:
                        detail = f"U+{cp:04X}@{location or '默认值'}"
                        if kind == "宽度":
                            detail += f" 源={source_width} 实际={target_width}"
                        samples[kind].append(detail)
    for kind, count in counts.items():
        if count:
            problems.append(f"{label} {kind}差异 {count} 处：" + ", ".join(samples[kind]))
    return problems


def metrics(f: TTFont):
    o, h = f["OS/2"], f["hhea"]
    return dict(upm=f["head"].unitsPerEm, hhea=(h.ascent, h.descent, h.lineGap),
                typo=(o.sTypoAscender, o.sTypoDescender, o.sTypoLineGap),
                win=(o.usWinAscent, o.usWinDescent), useTypo=bool(o.fsSelection & (1 << 7)))


def features(f: TTFont) -> set[str]:
    tags: set[str] = set()
    for t in ("GSUB", "GPOS"):
        if t in f and f[t].table.FeatureList:
            tags |= {r.FeatureTag for r in f[t].table.FeatureList.FeatureRecord}
    return tags


def is_mark(c: int) -> bool:
    return unicodedata.category(chr(c)) in ("Mn", "Me")


def _latin(c):
    return c < 0x370 or 0x1D00 <= c <= 0x1DBF or 0x1E00 <= c <= 0x1EFF or 0x2C60 <= c <= 0x2C7F or 0xA720 <= c <= 0xA7FF


def _letter(c):
    return unicodedata.category(chr(c))[0] == "L"


# 现实中会出现的「基字 + 组合符号」组合；其余（如数字 + 希伯来点）只是理论上的拆散，不报
GROUPS = {
    "拉丁/IPA 字母 + 组合附加符号": (lambda b: _latin(b) and _letter(b), lambda m: 0x300 <= m <= 0x36F or 0x1AB0 <= m <= 0x1AFF or 0x1DC0 <= m <= 0x1DFF),
    "希腊/西里尔 + 组合附加符号": (lambda b: 0x370 <= b <= 0x52F and _letter(b), lambda m: 0x300 <= m <= 0x36F or 0x483 <= m <= 0x489),
    "注音符号 + 组合声调": (lambda b: 0x3100 <= b <= 0x312F or 0x31A0 <= b <= 0x31BF, lambda m: 0x300 <= m <= 0x36F),
    "假名 + 浊音/半浊音组合符": (lambda b: 0x3041 <= b <= 0x30FF or 0x31F0 <= b <= 0x31FF, lambda m: m in (0x3099, 0x309A)),
    "阿拉伯/希伯来字母 + 附加符号": (lambda b: (0x590 <= b <= 0x6FF or 0xFB1D <= b <= 0xFDFF) and _letter(b), lambda m: 0x591 <= m <= 0x6ED or 0x8D3 <= m <= 0x8FF or m == 0xFB1E),
}


def split_marks(reach: list[set[int]], cover: set[int]) -> dict[str, list[str]]:
    marks = [c for c in cover if is_mark(c)]
    out: dict[str, list[str]] = {}
    for group, (fb, fm) in GROUPS.items():
        bases = [c for c in cover if fb(c)]
        pairs = []
        for m in marks:
            if not fm(m):
                continue
            ok = set().union(*(s for s in reach if m in s))
            for b in bases:
                if b in ok:
                    continue
                comp = unicodedata.normalize("NFC", chr(b) + chr(m))
                if len(comp) == 1 and ord(comp) in cover:
                    continue  # 浏览器先合成预组合字符，不受影响
                pairs.append(chr(b) + chr(m))
        if pairs:
            out[group] = pairs
    return out


def split_ligatures(src: TTFont, reach: list[set[int]], cover: set[int]) -> int:
    if "GSUB" not in src or not src["GSUB"].table.LookupList:
        return 0
    rev: dict[str, int] = {}
    for c, g in src.getBestCmap().items():
        rev.setdefault(g, c)
    n = 0
    for lk in src["GSUB"].table.LookupList.Lookup:
        for st in lk.SubTable:
            typ = lk.LookupType
            if typ == 7:
                typ, st = st.ExtensionLookupType, st.ExtSubTable
            if typ != 4:
                continue
            for first, ligs in st.ligatures.items():
                for lig in ligs:
                    comps = [first, *lig.Component]
                    if all(g in rev for g in comps):
                        cs = [rev[g] for g in comps]
                        if all(c in cover for c in cs) and not any(all(c in s for c in cs) for s in reach):
                            n += 1
    return n


def audit(task: dict, base: Path) -> dict:
    path = lambda p: (base / p).resolve() if not Path(p).is_absolute() else Path(p)  # noqa: E731
    src = TTFont(path(task["src"]))
    src_cmap = src.getBestCmap()
    intended = set(src_cmap) & parse_range(task["intended_range"]) if task.get("intended_range") else set(src_cmap)
    rep: dict = dict(name=task["name"], problems=[], notes=[], shards=[])
    src_metrics, src_feats, shard_feats = metrics(src), features(src), set()
    reach: list[set[int]] = []
    for sh_cfg in task["shards"]:
        f = path(sh_cfg["file"])
        if not f.exists():
            rep["problems"].append(f"文件缺失：{f.name}")
            reach.append(set())
            continue
        sh = TTFont(f)
        cm = sh.getBestCmap()
        r = parse_range(sh_cfg["range"])
        reach.append(set(cm) & r)
        shard_feats |= features(sh)
        rep["shards"].append(dict(file=f.name, chars=len(cm), routed=len(reach[-1]), unrouted=len(set(cm) - r)))
        if metrics(sh) != src_metrics:
            rep["problems"].append(f"{f.name} 度量与源字体不一致：{metrics(sh)} != {src_metrics}")
        if set(cm) - set(src_cmap):
            rep["problems"].append(f"{f.name} 有 {len(set(cm) - set(src_cmap))} 个源字体没有的字")
        if set(cm) - r:
            rep["notes"].append(f"{f.name} 有 {len(set(cm) - r)} 个字在文件里、但不在该片声明范围内（取不到，除非别的片能覆盖）")
        rep["problems"].extend(compare_glyphs(src, sh, reach[-1], f.name))
        sh.close()
    cover = set().union(*reach) if reach else set()
    lost = sorted(intended - cover)
    if lost:
        rep["problems"].append(f"丢字 {len(lost)} 个：" + " ".join(f"U+{c:04X}" for c in lost[:40]))
    if src_feats - shard_feats:
        rep["notes"].append("所有分片都没保留的特性：" + ", ".join(sorted(src_feats - shard_feats)))
    if len(task["shards"]) > 1:
        for group, pairs in split_marks(reach, cover).items():
            rep["problems"].append(f"跨片拆散（{group}）{len(pairs)} 对，例：{' '.join(pairs[:12])}")
        n = split_ligatures(src, reach, cover)
        if n:
            rep["notes"].append(f"跨片连字 {n} 组（组成字符分在不同片，连字不生效，属已知限制）")
    if task.get("full"):
        full = TTFont(path(task["full"]))
        fc = full.getBestCmap()
        rep["problems"].extend(compare_glyphs(src, full, set(src_cmap) & set(fc), "整文件"))
        miss = len(set(src_cmap) - set(fc))
        if miss:
            rep["problems"].append(f"整文件与源字体不一致：丢 {miss} 字")
        full.close()
    src.close()
    return rep


def _run(args):
    task, base = args
    try:
        return audit(task, base)
    except Exception as e:  # noqa: BLE001
        return dict(name=task.get("name"), problems=[f"体检出错：{e!r}"], notes=[])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tasks", type=Path)
    ap.add_argument("--report-dir", type=Path)
    ap.add_argument("--jobs", type=int, default=6)
    a = ap.parse_args()
    tasks = json.loads(a.tasks.read_text())
    base = a.tasks.resolve().parent
    failed = 0
    with ProcessPoolExecutor(max_workers=a.jobs) as ex:
        for rep in ex.map(_run, [(t, base) for t in tasks]):
            mark = "✗" if rep["problems"] else "✓"
            failed += bool(rep["problems"])
            print(f"{mark} {rep['name']}")
            for p in rep["problems"]:
                print(f"    问题：{p}")
            for n in rep.get("notes", []):
                print(f"    提示：{n}")
            if a.report_dir:
                a.report_dir.mkdir(parents=True, exist_ok=True)
                (a.report_dir / f"{rep['name']}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    print(f"共 {len(tasks)} 项，{failed} 项有问题")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
