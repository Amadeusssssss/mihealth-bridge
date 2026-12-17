"""Xiaomi Mi Fitness (hlth.io.mi.com) RC4-drop1024 client and metric parsers."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from .xiaomi_auth import AuthCredentials, AuthError, XiaomiAuthManager


MI_APP_UA = "Android-7.1.1-1.0.0-ONEPLUS A3010-136-10002001001"


class RC4:
    """Standard RC4 cipher with 1024-byte keystream drop (RC4-drop1024)."""

    def __init__(self, key: bytes):
        self._s = list(range(256))
        j = 0
        key_len = len(key)
        for i in range(256):
            j = (j + self._s[i] + key[i % key_len]) & 0xFF
            self._s[i], self._s[j] = self._s[j], self._s[i]
        self._i = 0
        self._j = 0

    def init1024(self) -> "RC4":
        self.crypt(b"\x00" * 1024)
        return self

    def crypt(self, data: bytes) -> bytes:
        s = self._s
        i = self._i
        j = self._j
        out = bytearray(len(data))
        for idx, b in enumerate(data):
            i = (i + 1) & 0xFF
            j = (j + s[i]) & 0xFF
            s[i], s[j] = s[j], s[i]
            out[idx] = b ^ s[(s[i] + s[j]) & 0xFF]
        self._i = i
        self._j = j
        return bytes(out)


def gen_nonce() -> str:
    raw = os.urandom(8) + int(time.time() / 60).to_bytes(4, "big")
    return base64.b64encode(raw).decode("ascii")


def signed_nonce(ssecurity: str, nonce: str) -> str:
    h = hashlib.sha256(base64.b64decode(ssecurity) + base64.b64decode(nonce)).digest()
    return base64.b64encode(h).decode("ascii")


def sha1_sign(method: str, url: str, params: Dict[str, str], s_nonce: str) -> str:
    path = urllib.parse.urlparse(url).path
    parts = [method.upper(), path]
    for k, v in params.items():
        parts.append(f"{k}={v}")
    parts.append(s_nonce)
    raw = hashlib.sha1("&".join(parts).encode("utf-8")).digest()
    return base64.b64encode(raw).decode("ascii")


def rc4_params(method: str, url: str, ssecurity: str, params: Dict[str, str]) -> Tuple[Dict[str, str], str]:
    nonce = gen_nonce()
    s_nonce = signed_nonce(ssecurity, nonce)
    encoded_params: Dict[str, str] = dict(params)
    encoded_params["rc4_hash__"] = sha1_sign(method, url, encoded_params, s_nonce)
    key_bytes = base64.b64decode(s_nonce)
    for k, v in list(encoded_params.items()):
        encrypted = RC4(key_bytes).init1024().crypt(str(v).encode("utf-8"))
        encoded_params[k] = base64.b64encode(encrypted).decode("ascii")
    encoded_params["signature"] = sha1_sign(method, url, encoded_params, s_nonce)
    encoded_params["ssecurity"] = ssecurity
    encoded_params["_nonce"] = nonce
    return encoded_params, s_nonce


def decrypt_rc4_response(s_nonce: str, payload_b64: str) -> str:
    key_bytes = base64.b64decode(s_nonce)
    raw = RC4(key_bytes).init1024().crypt(base64.b64decode(payload_b64))
    return raw.decode("utf-8", errors="replace")


def _first_num(d: Dict[str, Any], keys: Iterable[str]) -> Optional[float]:
    for k in keys:
        if k in d and d[k] is not None and d[k] != "":
            try:
                return float(d[k])
            except (TypeError, ValueError):
                continue
    return None


def _first_int(d: Dict[str, Any], keys: Iterable[str]) -> Optional[int]:
    val = _first_num(d, keys)
    return int(round(val)) if val is not None else None


def _to_minutes(val: Optional[float]) -> Optional[int]:
    if val is None:
        return None
    # Xiaomi cloud sometimes returns seconds for sleep durations (e.g. 25200 instead of 420)
    if val > 1440:
        return int(round(val / 60.0))
    return int(round(val))


def _ts_to_date(ts: int, tz_offset_hours: int) -> str:
    tz = timezone(timedelta(hours=tz_offset_hours))
    return datetime.fromtimestamp(ts, tz=tz).strftime("%Y-%m-%d")


def _decode_item_value(item: Dict[str, Any]) -> Dict[str, Any]:
    val = item.get("value")
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            if isinstance(parsed, dict):
                return parsed
            return {"value": parsed}
        except json.JSONDecodeError:
            return {"raw_value": val}
    return {}


def parse_weight_record(item: Dict[str, Any], tz_offset_hours: int = 8) -> Optional[Dict[str, Any]]:
    val = _decode_item_value(item)
    ts = int(item.get("time") or val.get("time") or 0)
    if ts <= 0:
        return None
    weight = _first_num(val, ("weight", "body_weight", "kg"))
    if weight is None or weight <= 0:
        return None

    segment_keys = [
        k for k in val.keys()
        if any(tok in k.lower() for tok in ("segment", "arm", "leg", "trunk", "limb", "impedance"))
    ]
    segments = {k: val[k] for k in segment_keys} if segment_keys else None

    return {
        "measured_at": ts,
        "date": _ts_to_date(ts, tz_offset_hours),
        "sid": str(item.get("sid") or ""),
        "weight_kg": round(weight, 2),
        "body_fat_pct": _first_num(val, ("body_fat_rate", "fat_rate", "bfp", "body_fat", "fat")),
        "bmi": _first_num(val, ("bmi",)),
        "muscle_kg": _first_num(val, ("skeletal_muscle", "skeletal_muscle_mass", "muscle_mass", "muscle")),
        "visceral_fat": _first_num(val, ("visceral_fat", "visceral_fat_level")),
        "water_pct": _first_num(val, ("water_rate", "body_water", "moisture_rate", "water")),
        "bmr_kcal": _first_num(val, ("bmr", "basal_metabolism", "basal_metabolic_rate")),
        "bone_kg": _first_num(val, ("bone_mass", "bone")),
        "protein_pct": _first_num(val, ("protein_rate", "protein")),
        "body_age": _first_int(val, ("body_age", "metabolic_age")),
        "segments_json": json.dumps(segments, ensure_ascii=False) if segments else "",
        "raw_json": json.dumps(item, ensure_ascii=False),
        "updated_at": int(item.get("update_time") or ts),
    }


def parse_sleep_record(item: Dict[str, Any], tz_offset_hours: int = 8) -> Optional[Dict[str, Any]]:
    val = _decode_item_value(item)
    ts = int(item.get("time") or 0)
    bed_time = _first_int(val, ("bedtime", "bed_time", "start_time", "sleep_start_time")) or ts
    wake_time = _first_int(val, ("wake_up_time", "wake_time", "end_time", "sleep_end_time")) or 0
    if bed_time <= 0 and wake_time <= 0:
        return None

    duration_min = _to_minutes(_first_num(val, ("duration", "sleep_duration", "total_duration")))
    deep_min = _to_minutes(_first_num(val, ("sleep_deep_duration", "deep_sleep", "deep_duration", "deep_min")))
    light_min = _to_minutes(_first_num(val, ("sleep_light_duration", "light_sleep", "light_duration", "light_min")))
    rem_min = _to_minutes(_first_num(val, ("sleep_rem_duration", "rem_sleep", "rem_duration", "rem", "rem_min")))
    awake_min = _to_minutes(_first_num(val, ("sleep_awake_duration", "awake_duration", "awake", "awake_min")))

    if (
        (deep_min or 0) == 0
        and (light_min or 0) == 0
        and (rem_min or 0) == 0
        and isinstance(val.get("items"), list)
    ):
        stage_sec = {2: 0, 3: 0, 4: 0, 5: 0}
        for seg in val["items"]:
            if not isinstance(seg, dict):
                continue
            st = seg.get("state")
            s_t = seg.get("start_time")
            e_t = seg.get("end_time")
            if st in stage_sec and isinstance(s_t, (int, float)) and isinstance(e_t, (int, float)) and e_t > s_t:
                stage_sec[st] += int(e_t - s_t)
        if any(stage_sec.values()):
            deep_min = int(round(stage_sec[2] / 60.0))
            light_min = int(round(stage_sec[3] / 60.0))
            rem_min = int(round(stage_sec[4] / 60.0))
            if awake_min in (None, 0) and stage_sec[5] > 0:
                awake_min = int(round(stage_sec[5] / 60.0))

    if duration_min is None:
        parts = [x for x in (deep_min, light_min, rem_min) if x is not None]
        if parts:
            duration_min = sum(parts)
        elif wake_time > bed_time > 0:
            duration_min = int(round((wake_time - bed_time) / 60.0))

    if not duration_min or duration_min <= 0:
        return None

    anchor_ts = wake_time if wake_time > 0 else (ts if ts > 0 else bed_time)
    return {
        "date": _ts_to_date(anchor_ts, tz_offset_hours),
        "bed_time": bed_time,
        "wake_time": wake_time,
        "duration_min": duration_min,
        "deep_min": deep_min,
        "light_min": light_min,
        "rem_min": rem_min,
        "awake_min": awake_min,
        "score": _first_int(val, ("sleep_score", "score")),
        "sid": str(item.get("sid") or ""),
        "raw_json": json.dumps(item, ensure_ascii=False),
        "updated_at": int(item.get("update_time") or anchor_ts),
    }


def aggregate_daily_metrics(
    steps_items: List[Dict[str, Any]],
    rhr_items: List[Dict[str, Any]],
    hr_items: List[Dict[str, Any]],
    tz_offset_hours: int = 8,
) -> List[Dict[str, Any]]:
    by_date: Dict[str, Dict[str, Any]] = {}

    def ensure_day(d: str) -> Dict[str, Any]:
        if d not in by_date:
            by_date[d] = {
                "date": d,
                "steps": None,
                "calories_kcal": None,
                "distance_m": None,
                "resting_hr": None,
                "min_hr": None,
                "max_hr": None,
                "avg_hr": None,
                "_hr_samples": [],
                "raw_parts": {},
                "updated_at": 0,
            }
        return by_date[d]

    steps_seen: Dict[str, Dict[Tuple[int, str], Tuple[int, float, float]]] = {}
    for item in steps_items:
        val = _decode_item_value(item)
        ts = int(item.get("time") or val.get("time") or 0)
        if ts <= 0:
            continue
        d = _ts_to_date(ts, tz_offset_hours)
        entry = ensure_day(d)
        sid = str(item.get("sid") or "")
        steps = _first_int(val, ("steps", "step")) or 0
        kcal = _first_num(val, ("calories", "calorie", "kcal")) or 0.0
        dist = _first_num(val, ("distance",)) or 0.0
        bucket = steps_seen.setdefault(d, {})
        prev = bucket.get((ts, sid))
        if prev is None or steps >= prev[0]:
            bucket[(ts, sid)] = (steps, kcal, dist)
        entry["raw_parts"]["steps"] = item
        entry["updated_at"] = max(entry["updated_at"], int(item.get("update_time") or ts))

    for d, bucket in steps_seen.items():
        entry = ensure_day(d)
        entry["steps"] = sum(v[0] for v in bucket.values())
        entry["calories_kcal"] = round(sum(v[1] for v in bucket.values()), 1)
        entry["distance_m"] = round(sum(v[2] for v in bucket.values()), 1)

    for item in rhr_items:
        val = _decode_item_value(item)
        ts = int(item.get("time") or 0)
        if ts <= 0:
            continue
        d = _ts_to_date(ts, tz_offset_hours)
        entry = ensure_day(d)
        rhr = _first_int(val, ("resting_hr", "resting_heart_rate", "bpm", "hr", "value"))
        if rhr is not None and 30 <= rhr <= 220:
            entry["resting_hr"] = rhr
        entry["raw_parts"]["resting_heart_rate"] = item
        entry["updated_at"] = max(entry["updated_at"], int(item.get("update_time") or ts))

    for item in hr_items:
        val = _decode_item_value(item)
        ts = int(item.get("time") or 0)
        if ts <= 0:
            continue
        d = _ts_to_date(ts, tz_offset_hours)
        entry = ensure_day(d)
        bpm = _first_int(val, ("bpm", "hr", "heart_rate", "avg_hr", "value"))
        if bpm is not None and 30 <= bpm <= 240:
            entry["_hr_samples"].append(bpm)
        min_hr = _first_int(val, ("min_hr", "min"))
        max_hr = _first_int(val, ("max_hr", "max"))
        if min_hr is not None:
            entry["min_hr"] = min(entry["min_hr"], min_hr) if entry["min_hr"] is not None else min_hr
        if max_hr is not None:
            entry["max_hr"] = max(entry["max_hr"], max_hr) if entry["max_hr"] is not None else max_hr
        entry["raw_parts"]["heart_rate"] = item
        entry["updated_at"] = max(entry["updated_at"], int(item.get("update_time") or ts))

    result: List[Dict[str, Any]] = []
    for d in sorted(by_date.keys()):
        entry = by_date[d]
        samples = entry.pop("_hr_samples")
        if samples:
            if entry["min_hr"] is None:
                entry["min_hr"] = min(samples)
            if entry["max_hr"] is None:
                entry["max_hr"] = max(samples)
            entry["avg_hr"] = round(sum(samples) / len(samples), 1)
        raw_parts = entry.pop("raw_parts")
        entry["raw_json"] = json.dumps(raw_parts, ensure_ascii=False)
        result.append(entry)
    return result


class MiHealthClient:
    """Client for https://hlth.io.mi.com/app/v1/data/get_fitness_data_by_time."""

    def __init__(self, auth_manager: XiaomiAuthManager, region: str = "cn", tz_offset_hours: int = 8):
        self.auth = auth_manager
        self.region = (region or "cn").lower()
        self.tz_offset_hours = tz_offset_hours

    def _base_host(self) -> str:
        if not self.region or self.region == "cn":
            return "hlth.io.mi.com"
        return f"{self.region}.hlth.io.mi.com"

    def _build_cookies(self, creds: AuthCredentials) -> str:
        pairs = {
            "userId": creds.user_id,
            "serviceToken": creds.service_token,
            "yetAnotherServiceToken": creds.service_token,
            "locale": "zh_CN",
            "timezone": f"GMT{self.tz_offset_hours:+03d}:00",
            "is_daylight": "0",
            "dst_offset": "0",
            "channel": "MI_APP_STORE",
        }
        return "; ".join(f"{k}={v}" for k, v in pairs.items())

    def request_rc4(self, api_path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        creds = self.auth.get_credentials()
        if not creds or not creds.is_valid():
            raise AuthError("尚未登录小米账号")

        url = f"https://{self._base_host()}/{api_path.lstrip('/')}"
        for attempt in range(2):
            raw_params = {"data": json.dumps(payload, separators=(",", ":"), ensure_ascii=False)}
            signed_params, s_nonce = rc4_params("POST", url, creds.ssecurity, raw_params)
            body = urllib.parse.urlencode(signed_params).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "User-Agent": MI_APP_UA,
                    "X-XIAOMI-PROTOCAL-FLAG-CLI": "PROTOCAL-HTTP2",
                    "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept-Encoding": "identity",
                    "Cookie": self._build_cookies(creds),
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=25) as resp:
                    rsp_text = resp.read().decode("utf-8", errors="replace").strip()
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and attempt == 0:
                    creds = self.auth.refresh_service_token()
                    continue
                err_body = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"健康云接口 HTTP {exc.code}: {err_body[:200]}") from exc
            except urllib.error.URLError as exc:
                raise RuntimeError(f"请求健康云接口失败: {exc}") from exc

            if not rsp_text:
                return {}
            if not rsp_text.startswith("{"):
                rsp_text = decrypt_rc4_response(s_nonce, rsp_text)
            parsed = json.loads(rsp_text)
            if parsed.get("code") == 401 and attempt == 0:
                creds = self.auth.refresh_service_token()
                continue
            return parsed
        raise RuntimeError("健康云接口鉴权失败（重试后仍返回 401）")

    def fetch_metric(self, key: str, start_time: int, end_time: int) -> List[Dict[str, Any]]:
        start_ts = int(start_time)
        end_ts = int(end_time)
        if key in ("steps", "heart_rate") and (end_ts - start_ts) > 7 * 86400:
            all_items: List[Dict[str, Any]] = []
            cur_start = start_ts
            chunk_sec = 7 * 86400
            while cur_start < end_ts:
                cur_end = min(cur_start + chunk_sec, end_ts)
                all_items.extend(self._fetch_metric_window(key, cur_start, cur_end))
                cur_start = cur_end + 1
            return all_items
        return self._fetch_metric_window(key, start_ts, end_ts)

    def _fetch_metric_window(self, key: str, start_time: int, end_time: int) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        next_key: Optional[str] = None
        for _ in range(100):
            payload: Dict[str, Any] = {
                "start_time": int(start_time),
                "end_time": int(end_time),
                "key": key,
            }
            if next_key:
                payload["next_key"] = next_key
            resp = self.request_rc4("app/v1/data/get_fitness_data_by_time", payload)
            result = resp.get("result") if isinstance(resp.get("result"), dict) else resp
            batch = result.get("data_list") or []
            if isinstance(batch, list):
                items.extend(batch)
            if result.get("has_more") and result.get("next_key"):
                next_key = str(result["next_key"])
            else:
                break
        return items
