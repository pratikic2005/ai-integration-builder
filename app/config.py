"""Server settings, read once from the environment (and `.env`, via the builder package).

Local use needs none of these. A hosted deployment sets HOST=0.0.0.0 (the Dockerfile does) and should set
APP_PASSWORD so strangers cannot spend the Gemini quota.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, "").strip() or default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 8765
    password: str = ""                 # optional HTTP Basic password for the whole app (any username)
    live_per_hour: int = 10            # server-wide cap on live Gemini generations; 0 = unlimited
    session_ttl_s: int = 2 * 60 * 60   # idle visitor sessions are dropped after this long
    max_sessions: int = 200

    @property
    def local_only(self) -> bool:
        """Bound to this machine only: Host headers are then restricted to localhost names (DNS-rebinding guard)."""
        return self.host in LOOPBACK_HOSTS

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(host=os.environ.get("HOST", "").strip() or cls.host,
                   port=_int("PORT", cls.port),
                   password=os.environ.get("APP_PASSWORD", ""),
                   live_per_hour=_int("LIVE_GENERATIONS_PER_HOUR", cls.live_per_hour),
                   session_ttl_s=_int("SESSION_TTL_MINUTES", cls.session_ttl_s // 60) * 60,
                   max_sessions=_int("MAX_SESSIONS", cls.max_sessions))
