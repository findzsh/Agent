#!/usr/bin/env bash
# 可重复执行的独立安装脚本。
# - Python：skill 目录内 .venv，装 fonttools + brotli（venv 因 brew Python 升级失效时自动重建）
# - Node：skill 目录内 node_modules，装 playwright-core / pngjs / pixelmatch（不下载浏览器，用本机 Chrome）
set -euo pipefail
cd "$(dirname "$0")"
if ! .venv/bin/python -c "import fontTools, brotli" 2>/dev/null; then
  echo "  创建 Python 虚拟环境 .venv"
  rm -rf .venv
  python3 -m venv .venv
  .venv/bin/pip install -q --disable-pip-version-check -r requirements.txt
fi
echo "  ✓ Python：$(.venv/bin/python -c 'import fontTools; print("fonttools", fontTools.version)')"
if command -v npm >/dev/null; then
  if ! node -e "require.resolve('playwright-core');require.resolve('pngjs');require.resolve('pixelmatch')" 2>/dev/null; then
    echo "  安装 Node 依赖"
    npm install --silent --no-audit --no-fund
  fi
  echo "  ✓ Node：playwright-core $(node -p "require('playwright-core/package.json').version")"
else
  echo "  ! 未找到 npm：拆分与校验可用，浏览器像素比对（browser_check.mjs）不可用"
fi
CHROME="${CHROME_PATH:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
[[ -x "$CHROME" ]] || echo "  ! 未找到 Chrome：$CHROME（浏览器比对需设置 CHROME_PATH）"
