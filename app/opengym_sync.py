"""Idempotent bodyweight sync to openGym via Scoped API (/api/token/data)."""

import json
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request

from .storage import MiHealthStorage


def merge_bodyweight_entries(
    existing_list: List[Dict[str, Any]],
    new_entries: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], int]:
    """Merge daily weigh-ins idempotently by date ('d')."""
    by_date: Dict[str, Dict[str, Any]] = {}
    for item in existing_list or []:
        if isinstance(item, dict) and item.get("d"):
            by_date[str(item["d"])] = dict(item)

    changed = 0
    for entry in new_entries:
        d = str(entry["date"])
        w = round(float(entry["weight_kg"]), 2)
        t_ms = int(entry["measured_at"]) * 1000
        cur = by_date.get(d)
        if cur is not None:
            try:
                cur_w = float(cur.get("w"))
            except (TypeError, ValueError):
                cur_w = None
            if cur_w is not None and abs(cur_w - w) < 0.05:
                continue
        by_date[d] = {"d": d, "w": w, "t": t_ms}
        changed += 1

    merged = [by_date[d] for d in sorted(by_date.keys())]
    return merged, changed


class OpenGymSync:
    """Syncs daily bodyweight from SQLite to openGym using Scoped API token."""

    def __init__(self, base_url: str, api_token: str, sync_days: int = 30):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_token = (api_token or "").strip()
        self.sync_days = max(1, int(sync_days))

    @property
    def is_enabled(self) -> bool:
        return bool(self.base_url and self.api_token)

    def _request_json(
        self, method: str, path: str, body: Optional[Dict[str, Any]] = None
    ) -> Tuple[int, Dict[str, Any]]:
        url = f"{self.base_url}{path}"
        data_bytes = (
            json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            if body is not None
            else None
        )
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Accept": "application/json",
        }
        if data_bytes is not None:
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return resp.status, (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError:
                parsed = {"error": raw}
            return exc.code, parsed
        except urllib.error.URLError as exc:
            raise RuntimeError(f"连接 openGym 失败: {exc}") from exc

    def sync_weights(self, storage: MiHealthStorage) -> Dict[str, Any]:
        if not self.is_enabled:
            return {"status": "disabled", "updated": 0}

        daily_weights = storage.get_daily_weights(self.sync_days)
        if not daily_weights:
            return {"status": "no_data", "updated": 0}

        for _ in range(3):
            status, data = self._request_json("GET", "/api/token/data")
            if status != 200:
                err = data.get("error") or f"HTTP {status}"
                raise RuntimeError(f"读取 openGym 数据失败: {err}")

            state = data.get("state") or {}
            rev = data.get("rev", 0)
            wid = data.get("wid")
            existing_bw = state.get("bodyweight") or []

            merged_bw, changed = merge_bodyweight_entries(existing_bw, daily_weights)
            if changed == 0:
                return {"status": "up_to_date", "updated": 0}

            put_body: Dict[str, Any] = {
                "baseRev": rev,
                "state": {"bodyweight": merged_bw},
            }
            if isinstance(wid, str) and wid:
                put_body["baseWid"] = wid

            put_status, put_resp = self._request_json("PUT", "/api/token/data", put_body)
            if put_status == 200:
                return {"status": "synced", "updated": changed, "rev": put_resp.get("rev")}
            if put_status == 409:
                continue
            err = put_resp.get("error") or f"HTTP {put_status}"
            raise RuntimeError(f"写入 openGym 体重失败: {err}")

        raise RuntimeError("写入 openGym 体重连续 3 次遇到版本冲突 (409)")
