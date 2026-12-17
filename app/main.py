"""Entrypoint: background sync scheduler + built-in HTTP web UI (port 8125)."""

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import signal
import sys
import threading
import time
from typing import Any, Dict, Optional
import urllib.parse

from .config import Config
from .ha_exporter import export_ha_summary
from .mihealth_client import (
    MiHealthClient,
    aggregate_daily_metrics,
    parse_sleep_record,
    parse_weight_record,
)
from .opengym_sync import OpenGymSync
from .storage import MiHealthStorage
from .xiaomi_auth import AuthError, XiaomiAuthManager


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("mihealth-bridge")


INDEX_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>mihealth-bridge 控制台</title>
  <style>
    :root {
      --bg: #0f172a;
      --card: #1e293b;
      --border: #334155;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --ok: #22c55e;
      --warn: #f59e0b;
      --err: #ef4444;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0; padding: 20px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg); color: var(--text); line-height: 1.5;
    }
    .wrap { max-width: 920px; margin: 0 auto; display: grid; gap: 16px; }
    .card {
      background: var(--card); border: 1px solid var(--border);
      border-radius: 12px; padding: 18px 20px;
    }
    h1 { margin: 0 0 4px; font-size: 22px; }
    h2 { margin: 0 0 12px; font-size: 16px; color: var(--accent); }
    .sub { color: var(--muted); font-size: 13px; margin: 0; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; }
    .stat { background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 12px; }
    .stat .label { font-size: 12px; color: var(--muted); }
    .stat .val { font-size: 20px; font-weight: 600; margin-top: 4px; }
    .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
    button {
      background: var(--accent); color: #0f172a; border: 0; border-radius: 8px;
      padding: 9px 14px; font-weight: 600; cursor: pointer; font-size: 14px;
    }
    button.secondary { background: #334155; color: var(--text); }
    button.danger { background: #7f1d1d; color: #fecaca; }
    button:disabled { opacity: 0.5; cursor: not-allowed; }
    input {
      background: #0f172a; border: 1px solid var(--border); color: var(--text);
      border-radius: 8px; padding: 9px 12px; font-size: 14px; width: 100%;
    }
    .badge {
      display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; font-weight: 600;
    }
    .badge.ok { background: rgba(34,197,94,.2); color: #86efac; }
    .badge.warn { background: rgba(245,158,11,.2); color: #fcd34d; }
    .badge.err { background: rgba(239,68,68,.2); color: #fca5a5; }
    .qr-box {
      margin-top: 12px; padding: 14px; background: #0f172a; border-radius: 10px;
      border: 1px dashed var(--border); display: none; text-align: center;
    }
    .qr-box img { width: 220px; height: 220px; background: #fff; padding: 8px; border-radius: 8px; }
    pre {
      background: #0f172a; border: 1px solid var(--border); border-radius: 8px;
      padding: 12px; overflow: auto; max-height: 320px; font-size: 12px; color: #cbd5e1;
    }
    .msg { font-size: 13px; margin-top: 8px; color: var(--muted); }
  </style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <div class="row" style="justify-content: space-between;">
      <div>
        <h1>mihealth-bridge</h1>
        <p class="sub">小米运动健康云 → 本地 SQLite + Home Assistant + openGym 桥接服务</p>
      </div>
      <span id="authBadge" class="badge warn">加载中...</span>
    </div>
  </div>

  <div class="card">
    <h2>运行状态与数据概览</h2>
    <div class="grid" id="statsGrid">
      <div class="stat"><div class="label">小米账号</div><div class="val" id="uidVal">-</div></div>
      <div class="stat"><div class="label">最近体重 / 体脂</div><div class="val" id="weightVal">-</div></div>
      <div class="stat"><div class="label">最近睡眠</div><div class="val" id="sleepVal">-</div></div>
      <div class="stat"><div class="label">静息心率 / 今日步数</div><div class="val" id="dailyVal">-</div></div>
      <div class="stat"><div class="label">SQLite 归档条数</div><div class="val" id="countVal">-</div></div>
      <div class="stat"><div class="label">openGym 同步</div><div class="val" id="ogVal">-</div></div>
    </div>
    <div class="row" style="margin-top: 14px;">
      <button onclick="triggerSync(7)">立即同步 (近 7 天)</button>
      <button class="secondary" onclick="triggerSync(90)">全量回溯 (近 90 天)</button>
      <button class="secondary" onclick="refreshStatus()">刷新状态</button>
    </div>
    <div class="msg" id="syncMsg">最近同步：-</div>
  </div>

  <div class="card">
    <h2>小米账号登录（sid=miothealth）</h2>
    <div class="row">
      <button onclick="startQr()">生成登录二维码</button>
      <button class="danger" onclick="logout()">清除本地凭据</button>
    </div>
    <div class="qr-box" id="qrBox">
      <img id="qrImg" alt="小米登录二维码" />
      <div class="msg" id="qrStatus">请使用手机小米运动健康 / 米家 / 微信扫码确认</div>
    </div>
    <details style="margin-top: 14px;">
      <summary style="cursor: pointer; color: var(--muted); font-size: 13px;">兜底方式：手动粘贴 userId 与 passToken</summary>
      <div style="display: grid; gap: 10px; margin-top: 10px;">
        <input id="manualUid" placeholder="小米账号 userId（纯数字）" />
        <input id="manualPt" type="password" placeholder="passToken" />
        <button class="secondary" onclick="loginPassToken()">验证并保存 passToken</button>
      </div>
    </details>
    <div class="msg" id="authMsg"></div>
  </div>

  <div class="card">
    <h2>原始数据样本排查（核对 S800 / S5 字段）</h2>
    <button class="secondary" onclick="loadSamples()">加载最近原始 JSON 样本</button>
    <pre id="samplesPre" style="display: none; margin-top: 10px;"></pre>
  </div>
</div>

<script>
let qrTimer = null;

async function api(path, opts) {
  const r = await fetch(path, opts);
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}

async function refreshStatus() {
  try {
    const s = await api('/api/status');
    const badge = document.getElementById('authBadge');
    if (s.logged_in) {
      badge.className = 'badge ok';
      badge.textContent = '已登录: ' + s.user_id;
    } else {
      badge.className = 'badge warn';
      badge.textContent = '未登录';
    }
    document.getElementById('uidVal').textContent = s.logged_in ? s.user_id : '未登录';
    const sum = s.summary || {};
    const w = sum.weight_kg != null ? sum.weight_kg + ' kg' : '-';
    const bf = sum.body_fat_pct != null ? ' / ' + sum.body_fat_pct + '%' : '';
    document.getElementById('weightVal').textContent = w + bf;
    document.getElementById('sleepVal').textContent = sum.sleep_hours != null ? sum.sleep_hours + ' h' : '-';
    const rhr = sum.resting_hr != null ? sum.resting_hr + ' bpm' : '-';
    const stp = sum.steps_today != null ? sum.steps_today + ' 步' : '-';
    document.getElementById('dailyVal').textContent = rhr + ' / ' + stp;
    const c = s.counts || {};
    document.getElementById('countVal').textContent = `${c.weights||0}体脂 / ${c.sleeps||0}睡眠 / ${c.daily_metrics||0}天`;
    document.getElementById('ogVal').textContent = s.opengym_status || '-';
    document.getElementById('syncMsg').textContent =
      `最近同步：${s.last_sync_at || '暂无'} | 状态：${s.sync_status || '-'}${s.last_error ? ' | 错误：' + s.last_error : ''}`;
  } catch (e) {
    document.getElementById('syncMsg').textContent = '获取状态失败: ' + e.message;
  }
}

async function startQr() {
  if (qrTimer) clearInterval(qrTimer);
  const box = document.getElementById('qrBox');
  const st = document.getElementById('qrStatus');
  box.style.display = 'block';
  st.textContent = '正在获取二维码...';
  try {
    const res = await api('/api/auth/qr/start', { method: 'POST' });
    document.getElementById('qrImg').src = res.qr_url;
    st.textContent = '请使用小米账号扫码并确认登录...';
    qrTimer = setInterval(async () => {
      try {
        const p = await api('/api/auth/qr/poll?session_id=' + encodeURIComponent(res.session_id));
        if (p.status === 'success') {
          clearInterval(qrTimer);
          st.textContent = '登录成功！正在触发首次同步...';
          await refreshStatus();
          triggerSync(90);
        } else if (p.status === 'expired' || p.status === 'error' || p.status === 'not_found') {
          clearInterval(qrTimer);
          st.textContent = p.error || '二维码已失效，请重新生成';
        }
      } catch (err) {
        clearInterval(qrTimer);
        st.textContent = '轮询失败: ' + err.message;
      }
    }, 2000);
  } catch (e) {
    st.textContent = '生成二维码失败: ' + e.message;
  }
}

async function loginPassToken() {
  const user_id = document.getElementById('manualUid').value.trim();
  const pass_token = document.getElementById('manualPt').value.trim();
  const msg = document.getElementById('authMsg');
  msg.textContent = '正在验证 passToken...';
  try {
    const r = await api('/api/auth/passtoken', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_id, pass_token })
    });
    msg.textContent = '登录成功！UID: ' + r.user_id;
    await refreshStatus();
  } catch (e) {
    msg.textContent = '登录失败: ' + e.message;
  }
}

async function logout() {
  await api('/api/auth/logout', { method: 'POST' });
  document.getElementById('authMsg').textContent = '已清除本地凭据';
  await refreshStatus();
}

async function triggerSync(days) {
  document.getElementById('syncMsg').textContent = `正在同步近 ${days} 天数据，请稍候...`;
  try {
    const r = await api('/api/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ days })
    });
    document.getElementById('syncMsg').textContent = '同步完成: ' + JSON.stringify(r);
    await refreshStatus();
  } catch (e) {
    document.getElementById('syncMsg').textContent = '同步失败: ' + e.message;
  }
}

async function loadSamples() {
  const pre = document.getElementById('samplesPre');
  pre.style.display = 'block';
  pre.textContent = '加载中...';
  try {
    const r = await api('/api/debug/samples');
    pre.textContent = JSON.stringify(r, null, 2);
  } catch (e) {
    pre.textContent = '加载失败: ' + e.message;
  }
}

refreshStatus();
setInterval(refreshStatus, 15000);
</script>
</body>
</html>
"""


class BridgeService:
    """Coordinates auth, cloud sync, SQLite storage, HA export, and openGym sync."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.auth = XiaomiAuthManager(cfg.auth_path)
        self.storage = MiHealthStorage(cfg.db_path, tz_offset_hours=cfg.tz_offset_hours)
        self.client = MiHealthClient(self.auth, region=cfg.xiaomi_region, tz_offset_hours=cfg.tz_offset_hours)
        self.opengym = OpenGymSync(cfg.opengym_url, cfg.opengym_api_token, sync_days=cfg.opengym_sync_days)
        self._sync_lock = threading.Lock()
        self._stop_event = threading.Event()
        self.last_sync_at: str = self.storage.get_sync_state("last_sync_at", "") or ""
        self.sync_status: str = self.storage.get_sync_state("sync_status", "waiting_login") or "waiting_login"
        self.last_error: str = ""
        self.opengym_status: str = "enabled" if self.opengym.is_enabled else "disabled"

    def _now_str(self) -> str:
        tz = timezone(timedelta(hours=self.cfg.tz_offset_hours))
        return datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")

    def export_ha(self, status: Optional[str] = None) -> Dict[str, Any]:
        return export_ha_summary(
            self.storage,
            self.cfg.ha_summary_path,
            sync_status=status or self.sync_status,
            tz_offset_hours=self.cfg.tz_offset_hours,
        )

    def run_sync(self, days: Optional[int] = None) -> Dict[str, Any]:
        if not self._sync_lock.acquire(blocking=False):
            return {"status": "already_running"}

        try:
            creds = self.auth.get_credentials()
            if not creds or not creds.is_valid():
                self.sync_status = "waiting_login"
                self.last_error = "尚未登录小米账号"
                self.export_ha("waiting_login")
                return {"status": "waiting_login"}

            counts = self.storage.get_counts()
            if days is None:
                sync_days = (
                    self.cfg.initial_sync_days
                    if (counts["weights"] == 0 and counts["sleeps"] == 0)
                    else self.cfg.incremental_sync_days
                )
            else:
                sync_days = max(1, int(days))

            end_ts = int(time.time())
            start_ts = end_ts - sync_days * 86400
            logger.info("Starting Mi Fitness sync for last %d days...", sync_days)

            weight_items = self.client.fetch_metric("weight", start_ts, end_ts)
            sleep_items = self.client.fetch_metric("sleep", start_ts, end_ts)
            steps_items = self.client.fetch_metric("steps", start_ts, end_ts)
            rhr_items = self.client.fetch_metric("resting_heart_rate", start_ts, end_ts)
            hr_items = self.client.fetch_metric("heart_rate", start_ts, end_ts)

            weights = [
                r for r in (parse_weight_record(x, self.cfg.tz_offset_hours) for x in weight_items) if r
            ]
            sleeps = [
                r for r in (parse_sleep_record(x, self.cfg.tz_offset_hours) for x in sleep_items) if r
            ]
            dailies = aggregate_daily_metrics(
                steps_items, rhr_items, hr_items, tz_offset_hours=self.cfg.tz_offset_hours
            )

            w_n = self.storage.upsert_weights(weights)
            s_n = self.storage.upsert_sleeps(sleeps)
            d_n = self.storage.upsert_daily_metrics(dailies)

            og_res: Dict[str, Any] = {"status": "disabled", "updated": 0}
            if self.opengym.is_enabled:
                try:
                    og_res = self.opengym.sync_weights(self.storage)
                    self.opengym_status = f"{og_res.get('status')} ({og_res.get('updated', 0)})"
                except Exception as og_exc:
                    logger.warning("openGym sync failed: %s", og_exc)
                    self.opengym_status = f"error: {og_exc}"
            else:
                self.opengym_status = "disabled"

            self.last_sync_at = self._now_str()
            self.sync_status = "ok"
            self.last_error = ""
            self.storage.set_sync_state("last_sync_at", self.last_sync_at)
            self.storage.set_sync_state("sync_status", "ok")
            self.export_ha("ok")

            res = {
                "status": "ok",
                "days": sync_days,
                "fetched": {
                    "weight": w_n,
                    "sleep": s_n,
                    "daily_metrics": d_n,
                },
                "opengym": og_res,
                "synced_at": self.last_sync_at,
            }
            logger.info("Sync completed: %s", res)
            return res
        except AuthError as exc:
            self.sync_status = "auth_error"
            self.last_error = str(exc)
            self.storage.set_sync_state("sync_status", "auth_error")
            self.export_ha("auth_error")
            logger.error("Auth error during sync: %s", exc)
            return {"status": "auth_error", "error": str(exc)}
        except Exception as exc:
            self.sync_status = "error"
            self.last_error = str(exc)
            self.storage.set_sync_state("sync_status", "error")
            self.export_ha("error")
            logger.exception("Unexpected sync error")
            return {"status": "error", "error": str(exc)}
        finally:
            self._sync_lock.release()

    def get_status_payload(self) -> Dict[str, Any]:
        creds = self.auth.get_credentials()
        return {
            "logged_in": bool(creds and creds.is_valid()),
            "user_id": creds.user_id if creds else "",
            "sync_status": self.sync_status,
            "last_sync_at": self.last_sync_at,
            "last_error": self.last_error,
            "opengym_status": self.opengym_status,
            "counts": self.storage.get_counts(),
            "summary": self.storage.get_summary_data(),
        }

    def scheduler_loop(self) -> None:
        if self.auth.get_credentials():
            self.run_sync()
        else:
            self.export_ha("waiting_login")

        interval = self.cfg.sync_interval_minutes * 60
        while not self._stop_event.wait(interval):
            if self.auth.get_credentials():
                self.run_sync()

    def stop(self) -> None:
        self._stop_event.set()


def make_handler(service: BridgeService):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            logger.debug("HTTP %s - %s", self.address_string(), fmt % args)

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, code: int, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/":
                self._send_html(200, INDEX_HTML)
                return
            if parsed.path == "/api/status":
                self._send_json(200, service.get_status_payload())
                return
            if parsed.path == "/api/auth/qr/poll":
                qs = urllib.parse.parse_qs(parsed.query)
                sid = (qs.get("session_id") or [""])[0]
                self._send_json(200, service.auth.get_qr_status(sid))
                return
            if parsed.path == "/api/debug/samples":
                self._send_json(200, service.storage.get_latest_raw_samples())
                return
            if parsed.path == "/health":
                self._send_json(200, {"ok": True})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            try:
                if parsed.path == "/api/auth/qr/start":
                    self._send_json(200, service.auth.start_qr_login())
                    return
                if parsed.path == "/api/auth/passtoken":
                    body = self._read_json_body()
                    creds = service.auth.login_with_passtoken(
                        body.get("user_id", ""),
                        body.get("pass_token", ""),
                        body.get("device_id", ""),
                    )
                    self._send_json(200, {"ok": True, "user_id": creds.user_id})
                    return
                if parsed.path == "/api/auth/logout":
                    service.auth.clear_credentials()
                    service.sync_status = "waiting_login"
                    service.export_ha("waiting_login")
                    self._send_json(200, {"ok": True})
                    return
                if parsed.path == "/api/sync":
                    body = self._read_json_body()
                    days = body.get("days")
                    res = service.run_sync(days=int(days) if days is not None else None)
                    self._send_json(200, res)
                    return
                self._send_json(404, {"error": "not found"})
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

    return Handler


def main() -> None:
    cfg = Config.from_env()
    service = BridgeService(cfg)
    service.export_ha(service.sync_status)

    sched = threading.Thread(target=service.scheduler_loop, name="sync-scheduler", daemon=True)
    sched.start()

    server = ThreadingHTTPServer(("0.0.0.0", cfg.port), make_handler(service))

    def _shutdown(signum: int, _frame: Any) -> None:
        logger.info("Received signal %d, shutting down...", signum)
        service.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    logger.info("mihealth-bridge listening on 0.0.0.0:%d", cfg.port)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
