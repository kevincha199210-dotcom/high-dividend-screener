"""
纯高股息基本面（原始策略）双模 Web 服务 + 每个交易日 15:05 自动刷新调度器。
- 支持动态 API 模式（/api/latest, /api/history, /api/status, /api/refresh）
- 同时托管静态文件目录 public/（/ 与 /data/...）
- 兼容云端容器环境变量 PORT / HOST
仅依赖 Python 标准库（调用同目录 screener.py）。
"""
import argparse
import datetime
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import screener

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = screener.PUBLIC_DIR
STATIC_INDEX = os.path.join(PUBLIC_DIR, "index.html")
DATA_DIR_ABS = os.path.abspath(screener.DATA_DIR)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_lock = threading.Lock()
_state = {
    "running": False,
    "step": "idle",
    "pct": 0,
    "message": "就绪",
    "last_error": None,
    "last_updated": None,
    "auto_schedule": "每个交易日 15:05",
}
_last_auto_date = None


def _get_history_dates() -> list:
    if not os.path.exists(screener.HISTORY_DIR):
        return []
    dates = []
    for name in os.listdir(screener.HISTORY_DIR):
        if name.endswith(".json"):
            d = name[:-5]
            if DATE_RE.match(d):
                dates.append(d)
    dates.sort(reverse=True)
    return dates


def _get_status_snapshot() -> dict:
    with _lock:
        snap = dict(_state)
    if not snap["last_updated"] and os.path.exists(screener.LATEST_PATH):
        try:
            with open(screener.LATEST_PATH, "r", encoding="utf-8") as f:
                snap["last_updated"] = json.load(f).get("updated_at")
        except Exception:
            pass
    return snap


def _trigger_refresh(force_fin: bool = False, source: str = "manual") -> bool:
    """在后台线程触发一次选股刷新；如果已在运行则返回 False。"""
    with _lock:
        if _state["running"]:
            return False
        _state["running"] = True
        _state["step"] = "starting"
        _state["pct"] = 1
        _state["message"] = "定时任务启动刷新..." if source == "auto" else "正在启动刷新..."
        _state["last_error"] = None

    def _on_progress(step: str, pct: int, message: str):
        with _lock:
            _state["step"] = step
            _state["pct"] = pct
            _state["message"] = message

    def _worker():
        try:
            res = screener.run_screen(force_fin=force_fin, on_progress=_on_progress)
            with _lock:
                _state["running"] = False
                _state["step"] = "done"
                _state["pct"] = 100
                _state["message"] = f"已更新：{res['trade_date']}（共选出 {res['stats']['passed_count']} 只）"
                _state["last_updated"] = res.get("updated_at")
                _state["last_error"] = None
        except Exception as e:
            with _lock:
                _state["running"] = False
                _state["step"] = "error"
                _state["pct"] = 0
                _state["message"] = "刷新失败"
                _state["last_error"] = str(e)

    threading.Thread(target=_worker, daemon=True).start()
    return True


def _scheduler_loop():
    """后台调度线程：每周一至周五 15:05 后自动执行一次收盘选股。"""
    global _last_auto_date
    while True:
        try:
            now = datetime.datetime.now()
            today_str = now.strftime("%Y-%m-%d")
            if now.weekday() < 5 and (now.hour, now.minute) >= (15, 5):
                if _last_auto_date != today_str:
                    started = _trigger_refresh(force_fin=False, source="auto")
                    if started:
                        _last_auto_date = today_str
                        print(f"[AutoScheduler] {now.strftime('%Y-%m-%d %H:%M:%S')} 触发每日收盘自动刷新", flush=True)
        except Exception as e:
            print(f"[AutoScheduler] 调度异常: {e}", flush=True)
        time.sleep(30)


class ScreenerHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        if "/api/status" not in (self.path or ""):
            super().log_message(format, *args)

    def _send_json(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, filepath: str, content_type: str):
        with open(filepath, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            if not os.path.exists(STATIC_INDEX):
                self._send_json(404, {"error": "public/index.html 不存在"})
                return
            self._send_file(STATIC_INDEX, "text/html; charset=utf-8")
            return

        if path.startswith("/data/"):
            rel = path[len("/data/"):]
            if not rel or not rel.endswith(".json"):
                self._send_json(404, {"error": "Not found"})
                return
            target = os.path.abspath(os.path.join(DATA_DIR_ABS, rel))
            if not target.startswith(DATA_DIR_ABS + os.sep) or not os.path.isfile(target):
                self._send_json(404, {"error": "Not found"})
                return
            self._send_file(target, "application/json; charset=utf-8")
            return

        if path == "/api/latest":
            history_dates = _get_history_dates()
            status = _get_status_snapshot()
            if os.path.exists(screener.LATEST_PATH):
                with open(screener.LATEST_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self._send_json(200, {"data": data, "history_dates": history_dates, "status": status})
            else:
                self._send_json(200, {"data": None, "history_dates": history_dates, "status": status})
            return

        if path == "/api/history":
            qs = parse_qs(parsed.query)
            date_str = (qs.get("date") or [""])[0].strip()
            if not DATE_RE.match(date_str):
                self._send_json(400, {"error": "日期格式必须为 YYYY-MM-DD"})
                return
            hist_path = os.path.join(screener.HISTORY_DIR, f"{date_str}.json")
            if not os.path.exists(hist_path):
                self._send_json(404, {"error": f"未找到 {date_str} 的历史记录"})
                return
            with open(hist_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._send_json(200, {"data": data, "history_dates": _get_history_dates(), "status": _get_status_snapshot()})
            return

        if path == "/api/status":
            self._send_json(200, _get_status_snapshot())
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/refresh":
            qs = parse_qs(parsed.query)
            force_fin = (qs.get("force_fin") or ["0"])[0] == "1"
            started = _trigger_refresh(force_fin=force_fin, source="manual")
            status = _get_status_snapshot()
            self._send_json(202, {"started": started, "status": status})
            return

        self._send_json(404, {"error": "Not found"})


def main():
    env_port = os.environ.get("PORT")
    default_port = int(env_port) if (env_port and env_port.isdigit()) else 8765
    default_host = os.environ.get("HOST") or ("0.0.0.0" if env_port else "127.0.0.1")

    parser = argparse.ArgumentParser(description="纯高股息基本面每日收盘选股网页服务")
    parser.add_argument("--host", default=default_host, help="监听地址（默认 127.0.0.1；若设置 PORT 环境变量则为 0.0.0.0）")
    parser.add_argument("--port", type=int, default=default_port, help="监听端口（默认读取 PORT 或 8765）")
    args = parser.parse_args()

    global _last_auto_date
    now = datetime.datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    if os.path.exists(os.path.join(screener.HISTORY_DIR, f"{today_str}.json")):
        _last_auto_date = today_str

    threading.Thread(target=_scheduler_loop, daemon=True).start()

    server = ThreadingHTTPServer((args.host, args.port), ScreenerHandler)
    print(f"服务已启动: http://{args.host}:{args.port} （每个工作日 15:05 自动刷新）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭服务...", flush=True)
        server.server_close()


if __name__ == "__main__":
    main()
