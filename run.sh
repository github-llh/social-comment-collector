#!/usr/bin/env bash
# 一键安装依赖并启动本地控制台
set -euo pipefail
cd "$(dirname "$0")"

HOST="${SCC_HOST:-127.0.0.1}"
PORT="${SCC_PORT:-8899}"

if [ ! -d ".venv" ]; then
  echo "[setup] 创建独立虚拟环境 .venv"
  if command -v uv >/dev/null 2>&1; then
    uv venv .venv --python "${PYTHON:-python3}"
  else
    python3 -m venv .venv
  fi
fi

echo "[setup] 安装依赖"
if command -v uv >/dev/null 2>&1; then
  uv pip install --python .venv/bin/python -q -r requirements.txt
else
  ./.venv/bin/python -m pip install -q -U pip
  ./.venv/bin/python -m pip install -q -r requirements.txt
fi

if [ ! -f ".env" ]; then
  cp .env.example .env
  echo "[setup] 已生成 .env（可直接用默认值）"
fi

# 仅当使用 Playwright 自带内核时才需要下载 Chromium
CHANNEL="$(grep -E '^SCC_BROWSER_CHANNEL=' .env | cut -d= -f2 | tr -d '[:space:]' || true)"
if [ "${CHANNEL:-chrome}" = "chromium" ]; then
  ./.venv/bin/python -m playwright install chromium
fi

if [ ! -d "data" ]; then mkdir -p data; fi
if [ ! -d "profiles" ]; then mkdir -p profiles; fi

echo "[ready] 控制台 http://${HOST}:${PORT}"
if [ "${SCC_RELOAD:-0}" = "1" ]; then
  exec ./.venv/bin/python -m uvicorn app.main:app --host "$HOST" --port "$PORT" --reload --reload-dir app
else
  exec ./.venv/bin/python -m uvicorn app.main:app --host "$HOST" --port "$PORT"
fi
