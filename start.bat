@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动 纯高股息基本面 每日收盘选股看板...
echo 每个工作日 15:05 将自动更新收盘选股清单。
echo 浏览器将自动打开 http://127.0.0.1:8765
echo.
start "" "http://127.0.0.1:8765"
python server.py
pause
