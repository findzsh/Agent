#!/usr/bin/env python3
"""
给浏览器比对脚本提供抽样数据：从每个分片文件的 cmap 里均匀抽 N 个可见字符，并读取源字体的可变轴。
用法：sample_chars.py <源字体> <分片1.woff2> [分片2.woff2 ...] [--per-shard 60]
输出 JSON：{"axes": {"wght": [min, default, max], ...}, "shards": {"文件名": "抽样文本"}}
"""
import argparse
import json
import unicodedata

from fontTools.ttLib import TTFont

# 控制符、格式符、代理区、分隔符、空白、组合附加符不进抽样：不可见，或单独出现时会被浏览器补虚线圈干扰比对（字形一致性已由 font_subset.py 校验 4 覆盖）
SKIP_CATEGORIES = {"Cc", "Cf", "Cs", "Zl", "Zp", "Zs", "Mn", "Mc", "Me"}

parser = argparse.ArgumentParser()
parser.add_argument("src")
parser.add_argument("shards", nargs="+")
parser.add_argument("--per-shard", type=int, default=60)
args = parser.parse_args()

src = TTFont(args.src)
axes = {a.axisTag: [a.minValue, a.defaultValue, a.maxValue] for a in src["fvar"].axes} if "fvar" in src else {}
result = {"axes": axes, "shards": {}}
for path in args.shards:
    cps = sorted(cp for cp in TTFont(path).getBestCmap() if unicodedata.category(chr(cp)) not in SKIP_CATEGORIES)
    n = min(args.per_shard, len(cps))
    # 均匀抽样（含首尾），结果确定，便于复现
    picks = [cps[round(i * (len(cps) - 1) / (n - 1))] for i in range(n)] if n > 1 else cps
    result["shards"][path.rsplit("/", 1)[-1]] = "".join(chr(cp) for cp in dict.fromkeys(picks))
print(json.dumps(result, ensure_ascii=False))
