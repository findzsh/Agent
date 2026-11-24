#!/usr/bin/env node
/**
 * 真实 Chrome 中对比：整文件源字体 与 分片 CSS 渲染同一段文字。
 *
 * 判定：
 *   - 每个分片单独一段（抽样字符全部来自该片）：像素差必须为 0
 *   - --text 给的文本（调用方保证只落在一个分片内）：像素差必须为 0
 *   - 混排段（所有分片抽样拼在一起）：跨片字符之间的 kerning / 连字会丢失，属预期，只报告不判失败
 *   - 不得有失败请求，FontFace 不得为 error
 * 字重：可变字体取 wght 轴 min / default / max；静态字体取 CSS 里声明的 font-weight。
 *
 * 用法：node browser_check.mjs --font <源字体> --css <fonts-sharded.css>
 *         [--local <分片目录>]   把 CSS 里的分片 URL 换成本地文件（默认 CSS 所在目录；--remote 则保留原 URL，用于验证已上传 CDN）
 *         [--per-shard 60] [--text "额外严格比对文本"] [--chrome <Chrome 路径>] [--keep]
 */
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { execFileSync } from 'node:child_process'
import { parseArgs } from 'node:util'
import { createRequire } from 'node:module'
import { fileURLToPath, pathToFileURL } from 'node:url'

const skillRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const require = createRequire(path.join(skillRoot, 'package.json'))
const { chromium } = require('playwright-core')
const { PNG } = require('pngjs')
const pixelmatch = require('pixelmatch').default ?? require('pixelmatch')

const { values: opt } = parseArgs({
	options: {
		font: { type: 'string' },
		css: { type: 'string' },
		local: { type: 'string' },
		remote: { type: 'boolean', default: false },
		'per-shard': { type: 'string', default: '60' },
		text: { type: 'string' },
		chrome: { type: 'string', default: process.env.CHROME_PATH ?? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' },
		keep: { type: 'boolean', default: false },
	},
})
if (!opt.font || !opt.css) {
	console.error('用法：node browser_check.mjs --font <源字体> --css <fonts-sharded.css> [--local <分片目录> | --remote] [--per-shard 60] [--text ...]')
	process.exit(2)
}
if (opt.local && opt.remote) throw new Error('--local 与 --remote 不能同时指定')
if (!Number.isInteger(Number(opt['per-shard'])) || Number(opt['per-shard']) < 1) throw new Error('--per-shard 必须是正整数')
const fileUrl = file => pathToFileURL(file).href.replace(/'/g, '%27')
const fontPath = path.resolve(opt.font)
const cssPath = path.resolve(opt.css)
const localDir = path.resolve(opt.local ?? path.dirname(cssPath))
let css = fs.readFileSync(cssPath, 'utf8')

// 从 CSS 解析字体族、字重、字形与分片文件
const faces = [...css.matchAll(/@font-face\s*{((?:[^}\"']|"[^"]*"|'[^']*')*)}/g)].map((m) => m[1])
if (!faces.length) throw new Error(`${cssPath} 里没有 @font-face`)
const prop = (face, name) => face.match(new RegExp(`${name}\\s*:\\s*([^;]+);`))?.[1].trim()
const family = prop(faces[0], 'font-family').replace(/^['"]|['"]$/g, '')
const cssWeight = prop(faces[0], 'font-weight') ?? '400'
const cssStyle = prop(faces[0], 'font-style') ?? 'normal'
const shardFiles = faces.map((f) => prop(f, 'src').match(/url\(['"]?([^'")]+)['"]?\)/)[1].split('/').pop())
if (!opt.remote) {
	css = css.replace(/url\(['"]?([^'")]+)['"]?\)/g, (all, url) => {
		const file = path.join(localDir, url.split('/').pop())
		if (!fs.existsSync(file)) throw new Error(`本地找不到分片 ${file}（用 --local 指定分片目录，或 --remote 走原 URL）`)
		return `url('${fileUrl(file)}')`
	})
}

// 抽样：每片均匀抽 N 个可见字符（调用 skill 内 venv 的 fontTools）
const sample = JSON.parse(
	execFileSync(path.join(skillRoot, '.venv/bin/python'), [
		path.join(skillRoot, 'scripts/sample_chars.py'), fontPath,
		...shardFiles.map((f) => path.join(localDir, f)), '--per-shard', opt['per-shard'],
	], { encoding: 'utf8' }),
)
const weights = sample.axes.wght ? [...new Set(sample.axes.wght)] : cssWeight.split(/\s+/)
const fullWeight = sample.axes.wght ? `${sample.axes.wght[0]} ${sample.axes.wght[2]}` : cssWeight
// 源字体可为 TTF/OTF/WOFF/WOFF2，由浏览器根据文件内容识别格式。

const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
const groups = [
	...shardFiles.map((f) => ({ id: `shard-${f}`, label: f, text: sample.shards[f], strict: true })),
	...(opt.text ? [{ id: 'custom', label: '--text', text: opt.text, strict: true }] : []),
	{ id: 'mixed', label: '混排（跨片）', text: Object.values(sample.shards).join(''), strict: false },
]
const block = (fam, text) =>
	weights.map((w) => `<div class="b" style="font-family:'${fam}';font-weight:${w};font-style:${cssStyle}">${esc(text)}</div>`).join('')
const html = `<!doctype html><meta charset="utf-8"><style>
@font-face{font-family:'__FullFont';font-style:${cssStyle};font-weight:${fullWeight};src:url('${fileUrl(fontPath)}')}
${css}
body{margin:0;background:#fff}.b{width:1200px;font-size:20px;line-height:32px;word-break:break-all;padding:8px}
</style>
${groups.map((g, i) => `<div id="full${i}">${block('__FullFont', g.text)}</div><div id="shard${i}">${block(family, g.text)}</div>`).join('\n')}`
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'font-subset-browser-'))
const pageFile = path.join(tmpDir, 'check.html')
fs.writeFileSync(pageFile, html)

const browser = await chromium.launch({ executablePath: opt.chrome, args: ['--allow-file-access-from-files'] })
const page = await browser.newPage({ deviceScaleFactor: 1 })
const failed = []
const loaded = []
page.on('requestfailed', (req) => failed.push(`${req.url()} ${req.failure()?.errorText ?? ''}`))
page.on('requestfinished', async (req) => {
	const status = (await req.response())?.status()
	if (status >= 400) failed.push(`${status} ${req.url()}`)
	if (/\.woff2?(\?|$)/.test(req.url())) loaded.push(req.url().split('/').pop())
})
try {
	await page.goto(fileUrl(pageFile))
	const sampleText = Object.values(sample.shards).join('')
	if (!sampleText) throw new Error('没有可见抽样字符，无法进行浏览器像素校验')
	await page.evaluate(async ({ family, weights, style, text }) => {
	  for (const weight of weights) {
	    await document.fonts.load(`${style} ${weight} 20px "__FullFont"`, text)
	    await document.fonts.load(`${style} ${weight} 20px "${family}"`, text)
	  }
	}, { family, weights, style: cssStyle, text: sampleText })
	await page.evaluate(() => document.fonts.ready)
	const statuses = await page.evaluate(() => [...document.fonts].map((f) => `${f.family}:${f.status}`))

	let ok = failed.length === 0 && !statuses.some((s) => s.endsWith(':error'))
	  && statuses.includes('__FullFont:loaded')
	  && statuses.some(s => s === `${family}:loaded`)
	const shot = async (sel) => PNG.sync.read(await page.locator(sel).screenshot())
	console.log(`字体族 ${family}，字重 ${weights.join(' / ')}，每片抽样 ${opt['per-shard']} 字，分片来源 ${opt.remote ? '原 URL' : localDir}`)
	for (const [i, g] of groups.entries()) {
		const a = await shot(`#full${i}`)
		const b = await shot(`#shard${i}`)
		let result
		if (a.width !== b.width || a.height !== b.height) {
			result = `尺寸不同 ${a.width}x${a.height} vs ${b.width}x${b.height}`
		} else {
			const diff = new PNG({ width: a.width, height: a.height })
			result = pixelmatch(a.data, b.data, diff.data, a.width, a.height, { threshold: 0 })
			// 混排段的差异属预期，只在严格段失败或 --keep 时落差异图
			if (result > 0 && (g.strict || opt.keep)) {
				const file = path.join(tmpDir, `diff-${i}.png`)
				fs.writeFileSync(file, PNG.sync.write(diff))
				result = `${result}（差异图 ${file}）`
			}
		}
		const pass = result === 0
		if (g.strict && !pass) ok = false
		const mark = g.strict ? (pass ? '✓' : '✗') : '·'
		console.log(`  ${mark} ${g.label}：${[...g.text].length} 字，像素差 ${result}${g.strict ? '' : '（仅报告）'}`)
	}
	console.log('已加载字体文件', [...new Set(loaded)].sort())
	console.log('失败请求', failed)
	console.log('FontFace 状态', [...new Set(statuses)].join(' '))
	if (!opt.keep && ok) fs.rmSync(tmpDir, { recursive: true, force: true })
	else console.log('比对页面', pageFile)
	console.log(ok ? '浏览器比对通过' : '浏览器比对未通过')
	process.exitCode = ok ? 0 : 1
} finally {
  await browser.close()
}
