#!/usr/bin/env bash
# 可重复执行的独立安装脚本。
set -u
cd "$(dirname "$0")"
python3 larkcli.py install || echo "  (lark-cli 未装好不影响链接；fs-wiki 会降级运行)"
[[ -f .env ]] || echo "  ! 缺少 $(pwd)/.env：参考 .env.example 填 LARK_APP_ID / LARK_APP_SECRET"
exit 0
