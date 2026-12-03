#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "[1/2] 构建并启动容器（默认 mock，零 API key）..."
docker compose up --build -d

echo "[2/2] 等待 /health 就绪..."
for _ in $(seq 1 30); do
  if curl -fsS http://localhost:8000/health | grep -q '"status":"ok"'; then
    echo "Demo 地址: http://localhost:8000/"
    exit 0
  fi
  sleep 1
done

echo "健康检查未通过，请执行: docker compose logs -f app" >&2
exit 1
