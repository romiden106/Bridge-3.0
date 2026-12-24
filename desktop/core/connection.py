"""Authoritative GlassBridge connection state machine with timed pause & channel gates."""

import threading
import time
from typing import Callable

STATES = ("CONNECTED", "SEARCHING", "PAUSED", "SLEEPING", "DISCONNECTED", "ERROR")


class ConnectionManager:
    def __init__(self, on_change: Callable[[dict], None] | None = None, on_disconnect_peers: Callable[[], None] | None = None):
        self._lock = threading.Lock()
        self._on_change = on_change
        self._on_disconnect_peers = on_disconnect_peers
        self.state: str = "SEARCHING"
        self.paused_until: float = 0.0  # 0 = indefinite when state == PAUSED
        self.pause_reason: str = ""
        self.pause_clipboard: bool = False
        self.pause_transfers: bool = False
        self.pause_notifications: bool = False
        self.low_power: bool = False
        self.last_error: str = ""
        self.active_peer_count: int = 0
        self.reconnect_failures: int = 0
        self.discovery_runs: int = 0
        self.last_discovery_count: int = 0
        self._state_since: float = time.time()

    def snapshot(self) -> dict:
        with self._lock:
            now = time.time()
            rem = max(0, int(self.paused_until - now)) if (self.state == "PAUSED" and self.paused_until > 0) else 0
            return {
                "state": self.state,
                "paused_until": int(self.paused_until) if self.state == "PAUSED" else 0,
                "pause_remaining_sec": rem,
                "pause_reason": self.pause_reason if self.state == "PAUSED" else "",
                "pause_clipboard": self.pause_clipboard,
                "pause_transfers": self.pause_transfers,
                "pause_notifications": self.pause_notifications,
                "low_power": self.low_power,
                "last_error": self.last_error,
                "active_peers": self.active_peer_count,
                "since": int(self._state_since),
            }

    def _emit(self) -> None:
        if self._on_change:
            try:
                self._on_change(self.snapshot())
            except Exception:
                pass

    def is_accepting_traffic(self) -> bool:
        with self._lock:
            return self.state not in ("PAUSED", "DISCONNECTED")

    def allow_clipboard(self) -> bool:
        with self._lock:
            return self.state not in ("PAUSED", "DISCONNECTED") and not self.pause_clipboard

    def allow_transfers(self) -> bool:
        with self._lock:
            return self.state not in ("PAUSED", "DISCONNECTED") and not self.pause_transfers

    def allow_notifications(self) -> bool:
        with self._lock:
            return self.state not in ("PAUSED", "DISCONNECTED") and not self.pause_notifications

    def beacon_interval(self) -> float | None:
        """Returns adaptive UDP beacon interval in seconds, or None when silent."""
        with self._lock:
            if self.state in ("PAUSED", "DISCONNECTED"):
                return None
            if self.low_power or self.state == "SLEEPING":
                return 30.0
            if self.active_peer_count > 0:
                return 14.0
            return 3.5

    def set_peer_count(self, count: int) -> None:
        changed = False
        with self._lock:
            self.active_peer_count = max(0, count)
            if self.state in ("CONNECTED", "SEARCHING", "ERROR"):
                nxt = "CONNECTED" if self.active_peer_count > 0 else ("SLEEPING" if self.low_power else "SEARCHING")
                if nxt != self.state:
                    self.state = nxt
                    self._state_since = time.time()
                    if nxt == "CONNECTED":
                        self.last_error = ""
                    changed = True
        if changed:
            self._emit()

    def pause(self, minutes: int = 0, reason: str = "") -> dict:
        """Pause bridge traffic. minutes=0 means pause indefinitely until resumed."""
        with self._lock:
            self.state = "PAUSED"
            self.paused_until = (time.time() + minutes * 60) if minutes > 0 else 0.0
            self.pause_reason = reason or (f"Paused for {minutes} min" if minutes > 0 else "Paused until resumed")
            self._state_since = time.time()
        self._emit()
        if self._on_disconnect_peers:
            self._on_disconnect_peers()
        return self.snapshot()

    def disconnect(self) -> dict:
        with self._lock:
            self.state = "DISCONNECTED"
            self.paused_until = 0.0
            self.pause_reason = ""
            self._state_since = time.time()
        self._emit()
        if self._on_disconnect_peers:
            self._on_disconnect_peers()
        return self.snapshot()

    def sleep_standby(self, enabled: bool = True) -> dict:
        with self._lock:
            self.low_power = bool(enabled)
            if self.state not in ("PAUSED", "DISCONNECTED"):
                self.state = "SLEEPING" if self.low_power else ("CONNECTED" if self.active_peer_count > 0 else "SEARCHING")
                self._state_since = time.time()
        self._emit()
        return self.snapshot()

    def resume(self) -> dict:
        with self._lock:
            self.paused_until = 0.0
            self.pause_reason = ""
            self.last_error = ""
            self.pause_clipboard = False
            self.pause_transfers = False
            self.pause_notifications = False
            self.low_power = False
            self.state = "CONNECTED" if self.active_peer_count > 0 else "SEARCHING"
            self._state_since = time.time()
        self._emit()
        return self.snapshot()

    def set_channels(
        self,
        clipboard: bool | None = None,
        transfers: bool | None = None,
        notifications: bool | None = None,
        low_power: bool | None = None,
    ) -> dict:
        with self._lock:
            if clipboard is not None:
                self.pause_clipboard = bool(clipboard)
            if transfers is not None:
                self.pause_transfers = bool(transfers)
            if notifications is not None:
                self.pause_notifications = bool(notifications)
            if low_power is not None:
                self.low_power = bool(low_power)
                if self.state not in ("PAUSED", "DISCONNECTED"):
                    self.state = "SLEEPING" if self.low_power else ("CONNECTED" if self.active_peer_count > 0 else "SEARCHING")
                    self._state_since = time.time()
        self._emit()
        return self.snapshot()

    def set_error(self, message: str) -> None:
        with self._lock:
            self.last_error = message[:160]
            self.reconnect_failures += 1
            if self.state not in ("PAUSED", "DISCONNECTED"):
                self.state = "ERROR"
                self._state_since = time.time()
        self._emit()

    def tick(self) -> None:
        """Called every ~1s by background timer to auto-resume expired pauses."""
        should_resume = False
        with self._lock:
            if self.state == "PAUSED" and self.paused_until > 0 and time.time() >= self.paused_until:
                should_resume = True
        if should_resume:
            self.resume()

    def set_low_power(self, enabled: bool) -> dict:
        return self.sleep_standby(enabled)
