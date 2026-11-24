#!/usr/bin/env bash
# 可重复执行；安装失败返回非零，不误报为安装成功。
set -euo pipefail
cd "$(dirname "$0")"
python3 larkcli.py install
if [[ -z "${LARK_APP_ID:-}" || -z "${LARK_APP_SECRET:-}" ]]; then
  if [[ ! -f "${FS_WIKI_ENV:-.env}" ]]; then
    echo "  提示：运行前请配置 LARK_APP_ID / LARK_APP_SECRET；可使用环境变量或 .env.example 对应的本地文件"
  fi
fi
