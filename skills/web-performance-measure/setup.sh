#!/usr/bin/env bash
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SKILL_DIR"

command -v node >/dev/null || { echo "缺少 node" >&2; exit 1; }
command -v npm >/dev/null || { echo "缺少 npm" >&2; exit 1; }

if [[ -f package-lock.json ]]; then
  npm ci
else
  npm install
fi

node --test scripts/*.test.mjs
