"""Authenticated device pairing, salted token hashing, rate limiting, and per-device permissions."""

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

DEFAULT_PERMS = {
    "files": True,
    "clipboard": True,
    "remote_input": True,
    "notifications": True,
    "media_power": True,
}

PROFILES = {
    "personal": dict(DEFAULT_PERMS),
    "studio": {k: k == "files" for k in DEFAULT_PERMS},
    "guest": {k: k == "files" for k in DEFAULT_PERMS},
}
PAIR_CODE_TTL_SEC = 300  # 5 minutes
RATE_WINDOW_SEC = 60
RATE_MAX_ATTEMPTS = 6


def _hash_token(token: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{token}".encode("utf-8")).hexdigest()


class SecurityManager:
    def __init__(self, devices_path: Path, legacy_token: str = ""):
        self.path = devices_path
        self._lock = threading.Lock()
        self._devices: dict[str, dict] = {}
        self._pair_code: str = ""
        self._pair_expires: float = 0.0
        self._profile = "studio"
        self._attempts: dict[str, list[float]] = {}
        self._legacy_token = legacy_token.strip()
        self._load()
        self.rotate_pair_code()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for d in raw:
                    if isinstance(d, dict) and d.get("device_id") and d.get("token_hash"):
                        perms = dict(DEFAULT_PERMS)
                        perms.update({k: bool(v) for k, v in d.get("permissions", {}).items() if k in DEFAULT_PERMS})
                        d["permissions"] = perms
                        self._devices[d["device_id"]] = d
        except Exception:
            pass

    def _save(self) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(list(self._devices.values()), indent=2), encoding="utf-8")
            tmp.replace(self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except Exception:
            pass

    def rotate_pair_code(self, ttl: int = PAIR_CODE_TTL_SEC, custom: str | None = None, profile: str | None = None) -> dict:
        with self._lock:
            if profile in PROFILES:
                self._profile = profile
            if custom:
                self._pair_code = custom
            else:
                self._pair_code = f"{secrets.randbelow(900000) + 100000}"
            self._pair_expires = time.time() + max(30, ttl)
            return {
                "code": self._pair_code,
                "profile": self._profile,
                "expires_at": int(self._pair_expires),
                "ttl_sec": int(self._pair_expires - time.time()),
            }

    def get_pair_code(self) -> dict:
        with self._lock:
            now = time.time()
            if not self._pair_code or now >= self._pair_expires:
                self._pair_code = f"{secrets.randbelow(900000) + 100000}"
                self._pair_expires = now + PAIR_CODE_TTL_SEC
            return {
                "code": self._pair_code,
                "profile": self._profile,
                "expires_at": int(self._pair_expires),
                "ttl_sec": max(0, int(self._pair_expires - now)),
            }

    def _check_rate_limit(self, client_ip: str) -> tuple[bool, int]:
        now = time.time()
        if len(self._attempts) > 512:
            self._attempts = {ip: ts for ip,ts in self._attempts.items() if ts and now-ts[-1] < RATE_WINDOW_SEC}
        bucket = [t for t in self._attempts.get(client_ip, []) if now - t < RATE_WINDOW_SEC]
        self._attempts[client_ip] = bucket
        if len(bucket) >= RATE_MAX_ATTEMPTS:
            retry = max(1, int(RATE_WINDOW_SEC - (now - bucket[0])))
            return False, retry
        return True, 0

    def _record_failure(self, client_ip: str) -> None:
        self._attempts.setdefault(client_ip, []).append(time.time())

    def exchange_pair_code(
        self,
        code: str,
        device_name: str,
        platform: str,
        client_ip: str,
        device_id: str | None = None,
        allow_legacy: bool = True,
    ) -> tuple[bool, dict]:
        with self._lock:
            ok_rate, retry = self._check_rate_limit(client_ip)
            if not ok_rate:
                return False, {"error": f"Too many pairing attempts. Wait {retry}s.", "status": 429}

            supplied = (code or "").strip()
            now = time.time()
            valid_temp = bool(self._pair_code and now < self._pair_expires and hmac.compare_digest(supplied, self._pair_code))
            valid_legacy = bool(allow_legacy and self._legacy_token and hmac.compare_digest(supplied, self._legacy_token))

            if not (valid_temp or valid_legacy):
                self._record_failure(client_ip)
                expired = bool(self._pair_code and now >= self._pair_expires and hmac.compare_digest(supplied, self._pair_code))
                msg = "Pairing code expired — click Refresh Code on PC." if expired else "Invalid pairing code."
                return False, {"error": msg, "status": 401}

            # Issue strong per-device bearer token (stored only as salted SHA-256 hash)
            # Do not let an untrusted pairing request overwrite a trusted device
            # identity and inherit its permissions. Re-pairing creates a new identity.
            import re
            did = re.sub(r"[^A-Za-z0-9_-]", "", str(device_id or ""))[:40] or f"dev_{secrets.token_hex(8)}"
            if did in self._devices:
                did = f"dev_{secrets.token_hex(12)}"
            raw_token = f"gb3_{secrets.token_urlsafe(32)}"
            salt = secrets.token_hex(12)
            existing = None
            perms = dict(PROFILES[self._profile])
            record = {
                "device_id": did,
                "device_name": (device_name or "Android Device").strip()[:48],
                "platform": (platform or "android").strip()[:20],
                "salt": salt,
                "token_hash": _hash_token(raw_token, salt),
                "created_at": existing["created_at"] if existing else int(now),
                "last_seen": int(now),
                "last_ip": client_ip,
                "permissions": perms,
                "profile": self._profile,
                "expires_at": int(now)+86400 if self._profile == "guest" else 0,
                "revoked": False,
            }
            self._devices[did] = record
            # Rotate one-time pairing code immediately after successful use
            if valid_temp:
                self._pair_code = f"{secrets.randbelow(900000) + 100000}"
                self._pair_expires = now + PAIR_CODE_TTL_SEC
            self._save()
            return True, {
                "device_id": did,
                "token": raw_token,
                "permissions": perms,
            }

    def authenticate_token(self, token: str, client_ip: str = "", allow_legacy: bool = True) -> dict | None:
        tok = (token or "").strip()
        if not tok:
            return None
        with self._lock:
            now = int(time.time())
            for rec in self._devices.values():
                if rec.get("revoked") or (rec.get("expires_at") and rec["expires_at"] <= time.time()):
                    continue
                expected = rec.get("token_hash", "")
                calc = _hash_token(tok, rec.get("salt", ""))
                if hmac.compare_digest(calc, expected):
                    if now - rec.get("last_seen", 0) >= 60 or (client_ip and rec.get("last_ip") != client_ip):
                        rec["last_seen"] = now
                        if client_ip:
                            rec["last_ip"] = client_ip
                        self._save()
                    return {
                        "device_id": rec["device_id"],
                        "device_name": rec["device_name"],
                        "platform": rec["platform"],
                        "permissions": dict(rec["permissions"]),
                        "profile": rec.get("profile", "personal"),
                        "expires_at": rec.get("expires_at", 0),
                        "legacy": False,
                    }
            if allow_legacy and self._legacy_token and hmac.compare_digest(tok, self._legacy_token):
                return {
                    "device_id": "legacy_v2",
                    "device_name": "Legacy v2 Client",
                    "platform": "android",
                    "permissions": dict(DEFAULT_PERMS),
                    "legacy": True,
                }
        return None

    def has_permission(self, device: dict | None, perm: str) -> bool:
        if device is None:
            return False
        if device.get("local"):
            return True
        return bool(device.get("permissions", {}).get(perm, False))

    def list_devices(self) -> list[dict]:
        with self._lock:
            out = []
            for rec in self._devices.values():
                if rec.get("revoked") or (rec.get("expires_at") and rec["expires_at"] <= time.time()):
                    continue
                out.append({
                    "device_id": rec["device_id"],
                    "device_name": rec["device_name"],
                    "platform": rec["platform"],
                    "created_at": rec["created_at"],
                    "last_seen": rec["last_seen"],
                    "last_ip": rec.get("last_ip", ""),
                    "permissions": dict(rec["permissions"]),
                    "profile": rec.get("profile", "personal"),
                    "expires_at": rec.get("expires_at", 0),
                })
            out.sort(key=lambda x: x["last_seen"], reverse=True)
            return out

    def update_permissions(self, device_id: str, patch: dict) -> dict | None:
        with self._lock:
            rec = self._devices.get(device_id)
            if not rec or rec.get("revoked"):
                return None
            for k, v in patch.items():
                if k in DEFAULT_PERMS:
                    rec["permissions"][k] = bool(v)
            self._save()
            return dict(rec["permissions"])

    def rename_device(self, device_id: str, new_name: str) -> bool:
        with self._lock:
            rec = self._devices.get(device_id)
            if not rec or rec.get("revoked"):
                return False
            rec["device_name"] = new_name.strip()[:48] or rec["device_name"]
            self._save()
            return True

    def revoke_device(self, device_id: str) -> bool:
        with self._lock:
            if device_id not in self._devices:
                return False
            del self._devices[device_id]
            self._save()
            return True

    def clear_legacy_token(self) -> None:
        with self._lock:
            self._legacy_token = ""


import os  # noqa: E402
