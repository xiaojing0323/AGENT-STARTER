@echo off
setlocal
cd /d "%~dp0"

echo [1/2] 构建并启动容器（默认 mock，零 API key）...
docker compose up --build -d
if errorlevel 1 (
  echo 启动失败：请确认 Docker Desktop 已运行。
  exit /b 1
)

echo [2/2] 等待 /health 就绪...
powershell -NoProfile -Command ^
  "$ok=$false; for($i=0;$i -lt 30;$i++){ try{ $r=Invoke-RestMethod http://localhost:8000/health -TimeoutSec 2; if($r.status -eq 'ok'){ $ok=$true; break } }catch{}; Start-Sleep -Seconds 1 }; if(-not $ok){ Write-Host '健康检查未通过，请执行 docker compose logs -f app'; exit 1 }"
if errorlevel 1 exit /b 1

echo Demo 地址: http://localhost:8000/
start "" http://localhost:8000/
