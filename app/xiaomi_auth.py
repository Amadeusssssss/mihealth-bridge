"""Xiaomi Account QR login & passToken -> sid=miothealth session management."""

from dataclasses import dataclass, asdict
import http.cookiejar
import json
import os
import threading
import time
from typing import Any, Dict, Optional
import urllib.error
import urllib.parse
import urllib.request
import uuid


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
SID = "miothealth"


def _strip_xiaomi_prefix(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("&&&START&&&"):
        cleaned = cleaned[len("&&&START&&&"):].strip()
    return cleaned


def _parse_xiaomi_json(text: str) -> Dict[str, Any]:
    cleaned = _strip_xiaomi_prefix(text)
    if not cleaned:
        return {}
    return json.loads(cleaned)


@dataclass
class AuthCredentials:
    """Persisted Xiaomi authentication credentials for hlth.io.mi.com."""

    user_id: str
    pass_token: str
    ssecurity: str
    service_token: str
    device_id: str = ""
    c_user_id: str = ""
    updated_at: int = 0

    def is_valid(self) -> bool:
        return bool(self.user_id and self.pass_token and self.ssecurity and self.service_token)


class AuthError(RuntimeError):
    """Raised when Xiaomi authentication fails."""


class XiaomiAuthManager:
    """Manages QR login sessions, passToken exchange, and auth.json persistence."""

    def __init__(self, auth_path: str):
        self.auth_path = auth_path
        self._lock = threading.RLock()
        self._qr_sessions: Dict[str, Dict[str, Any]] = {}
        self._creds: Optional[AuthCredentials] = self._load_from_disk()

    def _load_from_disk(self) -> Optional[AuthCredentials]:
        if not os.path.exists(self.auth_path):
            return None
        try:
            with open(self.auth_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            creds = AuthCredentials(
                user_id=str(raw.get("user_id", "")),
                pass_token=str(raw.get("pass_token", "")),
                ssecurity=str(raw.get("ssecurity", "")),
                service_token=str(raw.get("service_token", "")),
                device_id=str(raw.get("device_id", "")),
                c_user_id=str(raw.get("c_user_id", "")),
                updated_at=int(raw.get("updated_at", 0)),
            )
            return creds if creds.is_valid() else None
        except Exception:
            return None

    def _save_to_disk(self, creds: AuthCredentials) -> None:
        parent = os.path.dirname(self.auth_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = self.auth_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(asdict(creds), f, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, self.auth_path)
        try:
            os.chmod(self.auth_path, 0o600)
        except OSError:
            pass

    def get_credentials(self) -> Optional[AuthCredentials]:
        with self._lock:
            return self._creds

    def clear_credentials(self) -> None:
        with self._lock:
            self._creds = None
            if os.path.exists(self.auth_path):
                try:
                    os.remove(self.auth_path)
                except OSError:
                    pass

    def login_with_passtoken(
        self, user_id: str, pass_token: str, device_id: str = "", c_user_id: str = ""
    ) -> AuthCredentials:
        """Exchange userId + passToken for sid=miothealth serviceToken & ssecurity."""
        uid = str(user_id).strip()
        pt = str(pass_token).strip()
        if not uid or not pt:
            raise AuthError("userId 和 passToken 不能为空")

        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

        cookie_parts = [f"userId={uid}", f"passToken={pt}"]
        if device_id:
            cookie_parts.append(f"deviceId={device_id}")
        if c_user_id:
            cookie_parts.append(f"cUserId={c_user_id}")
        cookie_header = "; ".join(cookie_parts)

        login_url = f"https://account.xiaomi.com/pass/serviceLogin?sid={SID}&_json=true"
        req = urllib.request.Request(
            login_url,
            headers={
                "User-Agent": USER_AGENT,
                "Cookie": cookie_header,
                "Accept": "application/json, text/plain, */*",
            },
            method="GET",
        )
        try:
            with opener.open(req, timeout=20) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.URLError as exc:
            raise AuthError(f"请求小米登录接口失败: {exc}") from exc

        data = _parse_xiaomi_json(body)
        if data.get("code") != 0 and not data.get("location"):
            desc = data.get("desc") or data.get("message") or f"code={data.get('code')}"
            raise AuthError(f"passToken 换取会话失败: {desc}")

        ssecurity = str(data.get("ssecurity") or "")
        location = str(data.get("location") or "")
        new_uid = str(data.get("userId") or uid)
        new_pt = str(data.get("passToken") or pt)

        if not ssecurity or not location:
            raise AuthError("小米返回缺少 ssecurity 或 location，可能 passToken 已失效")

        sts_req = urllib.request.Request(
            location,
            headers={"User-Agent": USER_AGENT},
            method="GET",
        )
        try:
            with opener.open(sts_req, timeout=20) as sts_resp:
                sts_resp.read()
        except urllib.error.URLError as exc:
            raise AuthError(f"访问 serviceToken 回调地址失败: {exc}") from exc

        service_token = ""
        jar_device_id = device_id
        jar_c_uid = c_user_id or str(data.get("cUserId") or "")
        for cookie in jar:
            if cookie.name == "serviceToken" and cookie.value:
                service_token = cookie.value
            elif cookie.name == "deviceId" and cookie.value and not jar_device_id:
                jar_device_id = cookie.value
            elif cookie.name == "cUserId" and cookie.value and not jar_c_uid:
                jar_c_uid = cookie.value

        if not service_token:
            raise AuthError("未能从回调响应中获取到 serviceToken")

        creds = AuthCredentials(
            user_id=new_uid,
            pass_token=new_pt,
            ssecurity=ssecurity,
            service_token=service_token,
            device_id=jar_device_id,
            c_user_id=jar_c_uid,
            updated_at=int(time.time()),
        )
        with self._lock:
            self._creds = creds
            self._save_to_disk(creds)
        return creds

    def refresh_service_token(self) -> AuthCredentials:
        """Refresh sid=miothealth serviceToken using stored passToken."""
        with self._lock:
            creds = self._creds
        if not creds or not creds.pass_token or not creds.user_id:
            raise AuthError("未找到可用的 passToken，请重新登录")
        return self.login_with_passtoken(
            user_id=creds.user_id,
            pass_token=creds.pass_token,
            device_id=creds.device_id,
            c_user_id=creds.c_user_id,
        )

    def start_qr_login(self) -> Dict[str, Any]:
        """Request a Xiaomi QR login URL and start background long-polling."""
        query_params: Dict[str, str] = {
            "_qrsize": "240",
            "qs": f"%3Fsid%3D{SID}%26_json%3Dtrue",
            "sid": SID,
            "_group": "DEFAULT",
            "_locale": "zh_CN",
        }
        try:
            sl_req = urllib.request.Request(
                f"https://account.xiaomi.com/pass/serviceLogin?sid={SID}&_json=true",
                headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"},
                method="GET",
            )
            with urllib.request.urlopen(sl_req, timeout=15) as sl_resp:
                sl_data = _parse_xiaomi_json(sl_resp.read().decode("utf-8", errors="replace"))
            if sl_data.get("callback"):
                query_params["callback"] = str(sl_data["callback"])
            if sl_data.get("qs"):
                query_params["qs"] = str(sl_data["qs"])
        except Exception:
            pass

        params = urllib.parse.urlencode(query_params)
        url = f"https://account.xiaomi.com/longPolling/loginUrl?{params}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/plain, */*",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.URLError as exc:
            raise AuthError(f"获取小米登录二维码失败: {exc}") from exc

        data = _parse_xiaomi_json(raw)
        qr_url = str(data.get("qr") or "")
        lp_url = str(data.get("lp") or "")
        login_url = str(data.get("loginUrl") or "")
        timeout_sec = int(data.get("timeout") or 300)

        if not qr_url or not lp_url:
            raise AuthError(f"小米二维码接口返回异常: {data}")

        session_id = uuid.uuid4().hex
        session_info: Dict[str, Any] = {
            "session_id": session_id,
            "status": "pending",
            "qr_url": qr_url,
            "login_url": login_url,
            "lp_url": lp_url,
            "expires_at": int(time.time()) + timeout_sec,
            "error": "",
            "user_id": "",
        }
        with self._lock:
            # Prune old QR sessions
            now = int(time.time())
            stale = [k for k, v in self._qr_sessions.items() if now - v.get("expires_at", 0) > 300]
            for k in stale:
                self._qr_sessions.pop(k, None)
            self._qr_sessions[session_id] = session_info

        t = threading.Thread(
            target=self._poll_qr_worker,
            args=(session_id,),
            name=f"qr-poll-{session_id[:8]}",
            daemon=True,
        )
        t.start()
        return {
            "session_id": session_id,
            "status": "pending",
            "qr_url": qr_url,
            "login_url": login_url,
            "expires_in": timeout_sec,
        }

    def get_qr_status(self, session_id: str) -> Dict[str, Any]:
        with self._lock:
            sess = self._qr_sessions.get(session_id)
            if not sess:
                return {"session_id": session_id, "status": "not_found", "error": "会话不存在或已过期"}
            return {
                "session_id": sess["session_id"],
                "status": sess["status"],
                "user_id": sess.get("user_id", ""),
                "error": sess.get("error", ""),
            }

    def _poll_qr_worker(self, session_id: str) -> None:
        while True:
            with self._lock:
                sess = self._qr_sessions.get(session_id)
                if not sess or sess["status"] != "pending":
                    return
                if time.time() > sess["expires_at"]:
                    sess["status"] = "expired"
                    sess["error"] = "二维码已过期，请重新生成"
                    return
                lp_url = sess["lp_url"]

            req = urllib.request.Request(
                lp_url,
                headers={"User-Agent": USER_AGENT},
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=35) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
            except urllib.error.URLError as exc:
                # Long-polling timeout is normal; retry unless session expired
                msg = str(exc).lower()
                if "timed out" in msg or "timeout" in msg:
                    continue
                time.sleep(2)
                continue

            try:
                data = _parse_xiaomi_json(raw)
            except Exception:
                time.sleep(1)
                continue

            code = data.get("code")
            if code == 0 or ("passToken" in data and "userId" in data):
                uid = str(data.get("userId") or "")
                pt = str(data.get("passToken") or "")
                c_uid = str(data.get("cUserId") or "")
                location = str(data.get("location") or "")
                ssecurity = str(data.get("ssecurity") or "")
                try:
                    if pt and uid:
                        try:
                            creds = self.login_with_passtoken(uid, pt, c_user_id=c_uid)
                        except AuthError:
                            if location and ssecurity:
                                creds = self._finish_location_login(uid, pt, ssecurity, location, c_uid)
                            else:
                                raise
                    elif location and ssecurity and uid:
                        creds = self._finish_location_login(uid, pt, ssecurity, location, c_uid)
                    else:
                        raise AuthError("扫码成功但返回凭据不完整")
                    with self._lock:
                        if session_id in self._qr_sessions:
                            self._qr_sessions[session_id]["status"] = "success"
                            self._qr_sessions[session_id]["user_id"] = creds.user_id
                    return
                except Exception as exc:
                    with self._lock:
                        if session_id in self._qr_sessions:
                            self._qr_sessions[session_id]["status"] = "error"
                            self._qr_sessions[session_id]["error"] = str(exc)
                    return

            if code in (70016, 70022, 87001):
                with self._lock:
                    if session_id in self._qr_sessions:
                        self._qr_sessions[session_id]["status"] = "expired"
                        self._qr_sessions[session_id]["error"] = "二维码已失效，请重新生成"
                return

            time.sleep(1.5)

    def _finish_location_login(
        self, user_id: str, pass_token: str, ssecurity: str, location: str, c_user_id: str = ""
    ) -> AuthCredentials:
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        req = urllib.request.Request(location, headers={"User-Agent": USER_AGENT}, method="GET")
        with opener.open(req, timeout=20) as resp:
            resp.read()
        service_token = ""
        device_id = ""
        c_uid = c_user_id
        for cookie in jar:
            if cookie.name == "serviceToken" and cookie.value:
                service_token = cookie.value
            elif cookie.name == "deviceId" and cookie.value and not device_id:
                device_id = cookie.value
            elif cookie.name == "cUserId" and cookie.value and not c_uid:
                c_uid = cookie.value
        if not service_token:
            raise AuthError("未能从扫码回调中获取 serviceToken")
        creds = AuthCredentials(
            user_id=user_id,
            pass_token=pass_token,
            ssecurity=ssecurity,
            service_token=service_token,
            device_id=device_id,
            c_user_id=c_uid,
            updated_at=int(time.time()),
        )
        with self._lock:
            self._creds = creds
            self._save_to_disk(creds)
        return creds
