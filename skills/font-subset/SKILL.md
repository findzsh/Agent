---
name: font-subset
description: 字体按 unicode-range 拆分片并自动校验不丢字，产出分片 woff2、manifest 与 @font-face CSS。**触发场景**："拆字体包 / 拆分字体 / 字体分片 / 字体切片 / unicode-range 子集化 / 字体子集 / 校验丢字 / 分片有没有丢字 / 字体体积优化 / 字体太大加载慢 / 中文字体按需加载 / 给拉丁字体拆 latin 和 rest 两片 / 分片后浏览器像素比对"。内置中日文 9 片预设和按源字体 cmap 自动生成的拉丁 latin/rest 两片配置，5 项字形级校验 + 真实 Chrome 像素比对。**不要用于**：只想压缩单个字体文件格式（ttf→woff2）而不分片、字体授权问题、图标字体按使用量裁剪。
---
# font-subset

把一个字体文件按 unicode-range 拆成多个 woff2 分片，浏览器只下载页面实际用到的片；拆完自动校验分片没有丢字、字形和源字体一致，再在真实 Chrome 里做像素比对。

本 skill 自包含，所有命令用下面的变量：

```bash
SKILL=/path/to/agent/skills/font-subset
PY="$SKILL/.venv/bin/python"
```

首次使用（或 `.venv` / `node_modules` 不存在、brew 升级 Python 后 venv 失效）先执行 `bash "$SKILL/setup.sh"`，可重复执行。依赖：Python 3.10+、Node.js 22.19+ / npm、本机 Google Chrome（支持中文、空格安装目录；其他路径用 `CHROME_PATH` 环境变量或 `--chrome` 指定）。

## 何时用

- 中文 / 日文字体单档几 MB，整文件加载拖慢首屏、抢正文带宽
- 拉丁字体（Inter 等）想让纯英文页面只下载 latin 片
- 已有分片，要确认有没有丢字、字形是否走样

## 目录

| 路径 | 作用 |
| --- | --- |
| `scripts/font_subset.py` | 拆分 + 5 项不丢字校验 + 产出 CSS / manifest |
| `scripts/browser_check.mjs` | 真实 Chrome 中整文件与分片的像素比对 |
| `scripts/sample_chars.py` | 给像素比对从每片抽样字符、读可变轴（由 browser_check 调用） |
| `presets/cjk-shards.json` | 中日文 9 片预设 + 字体族独有 extraShards |
| `setup.sh` | 安装 `.venv`（fonttools、brotli）与 `node_modules`（playwright-core、pngjs、pixelmatch） |

## 步骤

### 1. 选分片配置（`--shards`）

| 取值 | 适用 | 说明 |
| --- | --- | --- |
| `cjk`（默认） | 中文、日文字体 | 9 片，按命中概率从高到低：`latin`（拉丁/数字/中西文标点/符号）、`cjk-lv1`（GB2312 一级 3755 字）、`cjk-lv2`（二级 3008 字）、`cjk-b1/b2/b3`（基本区非 GB2312，人名地名）、`cjk-extA`、`cjk-compat`（兼容 + 扩展 B 及以上）、`cjk-misc`（假名、注音、部首、CJK 符号）。字体族独有分片放在 `families.<名>.extraShards`，用 `--family` 追加（预设里 `NotoSansJP` 追加 `cjk-extG`） |
| `latin-rest` | 拉丁字体 | 按源字体 cmap 自动生成两片：`latin` = Google Fonts latin 子集范围；`rest` = 源字体 cmap 减去 latin 后合并成的连续区间，只列字体实际有的字 |
| JSON 路径 | 自定义 | 格式同 `presets/cjk-shards.json`：`{"shardOrder": [...], "shards": {"名": "U+0041-005A,..."}, "families": {...}}`。项目里已有分片配置（例如和前端 FontInjector 共用的一份）时，直接传那份，保证 CSS 与运行时声明同源 |

字体有预设范围之外的字（拆分时校验 1 会列出码点）时，复制预设改范围或加 `extraShards`。公共范围不要为个别字体放大，否则会影响其他字体族的声明。

### 2. 拆分 + 5 项校验

```bash
"$PY" "$SKILL/scripts/font_subset.py" <源字体> --prefix <文件名前缀> --out <输出目录> \
  [--shards cjk|latin-rest|<json>] [--family <字体族>] \
  [--css-family <CSS 字体族> --css-weight <字重> --css-style normal --cdn-base <CDN 目录 URL>]
```

| 参数 | 说明 |
| --- | --- |
| `src` | 源字体，ttf / otf / woff / woff2，静态或可变字体都行 |
| `--prefix` | 产物文件名前缀，产物为 `<前缀>-<分片名>.woff2`，如 `NotoSansJP-wght`、`Inter-opsz-wght` |
| `--out` | 输出目录，校验全部通过后才写入 |
| `--shards` | 分片配置，见上一步，默认 `cjk` |
| `--family` | 分片配置 `families` 里的字体族名，追加它的 `extraShards` |
| `--css-family` | 给了才产出 `fonts-sharded.css`，作为 `font-family` |
| `--css-weight` | 默认 `400`；可变字体写轴范围，如 `"100 900"` |
| `--css-style` | 默认 `normal` |
| `--cdn-base` | 分片上传后所在目录的 URL，写进 CSS 的 `src`；不给则留 `{CDN_BASE}` 占位 |

5 项校验，任一项不通过即退出码 1，输出目录不写任何文件：

1. 源字体每个字符都落在某个分片范围内
2. 分片范围两两不重叠
3. 每个分片的字符集等于「源字体字符集 ∩ 该片范围」，不多不少
4. 每个字符的字形轮廓（组件展开后）与步进宽度和源字体一致；可变字体在每个轴的最小值、默认值、最大值处各比对一次
5. 可变字体的轴定义（fvar）与源字体一致

产物：`<前缀>-<分片>.woff2`、`manifest.json`（每片文件名、字节数、字数、范围；源字体在某片没有字时记 `skipped`，不生成该片）、`shards.json`（本次实际使用的分片配置，`latin-rest` 自动生成的结果也在这里，可拷进项目复用）、`fonts-sharded.css`。

示例：

```bash
# 拉丁可变字体，自动生成 latin/rest
"$PY" "$SKILL/scripts/font_subset.py" Inter.woff2 --prefix Inter-opsz-wght --out out/Inter \
  --shards latin-rest --css-family Inter --css-weight "100 900" --cdn-base https://cdn.example.com/fonts/Inter
# 日文可变字体，CJK 预设 + NotoSansJP 独有的扩展 G 片
"$PY" "$SKILL/scripts/font_subset.py" NotoSansJP-wght.woff2 --prefix NotoSansJP-wght --out out/NotoSansJP \
  --family NotoSansJP --css-family NotoSansJP --css-weight "100 900" --cdn-base https://cdn.example.com/fonts/NotoSansJP
```

CJK 字体字多，校验 4 要在每个轴位置逐字比对轮廓，实测 NotoSansJP 可变字体（4.15MB、16732 字）拆分 + 校验约 1 分钟，更大的字体建议放后台跑并把输出写进日志。

### 3. 浏览器像素比对

```bash
node "$SKILL/scripts/browser_check.mjs" --font <源字体> --css <输出目录>/fonts-sharded.css \
  [--local <分片目录> | --remote] [--per-shard 60] [--text "严格比对文本"] [--chrome <路径>] [--keep]
```

| 参数 | 说明 |
| --- | --- |
| `--font` | 源字体（整文件，作为基准） |
| `--css` | 第 2 步产出的 CSS；字体族、字重、字形、分片文件名都从这里解析 |
| `--local` | 把 CSS 里的分片 URL 换成该目录下的本地文件，默认 CSS 所在目录（分片还没上传时用） |
| `--remote` | 保留 CSS 里的原 URL，验证已上传到 CDN 的分片；抽样仍读本地分片文件 |
| `--per-shard` | 每片均匀抽样的字数（含首尾，结果确定），默认 60；跳过控制符、空白、组合附加符 |
| `--text` | 额外严格比对的文本，调用方保证只落在一个分片内（如拉丁字体的 kerning / 连字样例） |
| `--keep` | 保留比对页面与差异图（默认通过后删除，严格段失败时自动保留） |

判定：每片单独一段（字符全部来自该片）和 `--text` 段像素差必须为 0；混排段（所有片抽样拼在一起）只报告；不得有失败请求，FontFace 不得为 `error`；同时显式等待源字体和分片字体加载，源字体必须处于 `loaded` 状态，避免系统回退字体造成假通过。没有可见抽样字符时不判通过。源字体不固定声明为 WOFF2，由浏览器识别 TTF/OTF/WOFF/WOFF2。可变字体在 wght 轴 min / default / max 三档字重各渲染一遍，静态字体用 CSS 里的字重。退出码 0 通过，1 不通过。

### 4. 交付

向用户汇报：每片字数与体积、5 项校验结果、像素比对结果，以及产物路径（`fonts-sharded.css`、`manifest.json`、分片 woff2）。然后提醒用户：

- 分片文件需用户自行上传到 CDN 的 `--cdn-base` 目录，上传后可用 `--remote` 再跑一次第 3 步，确认线上 URL 可访问、CORS 正常
- 保留原整文件：不支持 unicode-range 分片的场景（如导出 PDF、Canvas / WebGL 绘制文字、部分小程序或老旧内核、需要整包下发的离线包）仍需引用整文件

## 常见坑

- **unicode-range 不能覆盖整个 Unicode**：最后一片写成 `U+0000-10FFFF` 之类的兜底范围，页面上任何该字体没有的字（如中文）都会命中它，浏览器会白白下载这一片后再回退。`latin-rest` 的 rest 只列源字体实际有的码点，就是为了避免这一点。
- **跨片 kerning / 连字丢失属预期**：两个字分在不同分片时，它们之间的字距调整和连字无法生效（浏览器按片分别排版）。所以像素比对只对混排段做报告；拉丁字体的常用组合要放在同一片（latin 片已覆盖英文常用字符）。
- **分片总和大于原文件属正常**：每片都要带一份字体表头、OpenType 特性表和可变字体的变体数据，例如 Inter 0.33MB 拆成 latin 103KB + rest 306KB。用户只会下载命中的片，看单片体积即可。
- **校验失败不得产出**：任何一项校验不通过都不要交付，也不要手工拼 CSS 绕过。按报错里的码点扩大分片范围或加 `extraShards` 后重跑。
- **CSS 字重与源字体一致**：可变字体 `--css-weight` 写轴范围（如 `"100 900"`），否则浏览器只在声明的单一字重上使用该字体，其他字重会合成加粗。
- **`.venv` 失效**：brew 升级 Python 大版本后 venv 软链会断，重新执行 `setup.sh` 会自动重建。

## 回归检查

安装依赖后执行（需要 Chrome，`CHROME_PATH` 可覆盖默认路径）：

```bash
"$PY" -m unittest discover -s "$SKILL/tests" -p 'test_*.py'
```

测试在本地生成最小字体，覆盖 TTF、OTF、WOFF、WOFF2、中文空格路径与默认 CDN 占位符；不会下载字体或上传产物。Node 依赖通过纳入版本控制的锁文件执行 `npm ci`，不升级依赖版本。
