"""Runtime configuration, read from environment variables (see .env.example)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

Limit = Tuple[int, int]  # (max events, window seconds)

_UNITS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}


def parse_limits(spec: Optional[str]) -> List[Limit]:
    """Parse "10/hour;50/day" (or "20/15minute") into [(10, 3600), (50, 86400)]. Empty → unlimited."""
    limits: List[Limit] = []
    for part in re.split(r"[;,]", spec or ""):
        part = part.strip().lower()
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*/\s*(\d*)\s*(second|minute|hour|day)s?", part)
        if not m:
            raise ValueError(f"Geçersiz limit tanımı: {part!r} (örnek: 10/hour;50/day)")
        count, mult, unit = int(m.group(1)), int(m.group(2) or 1), m.group(3)
        limits.append((count, mult * _UNITS[unit]))
    return limits


def format_limits(limits: List[Limit]) -> str:
    if not limits:
        return "sınırsız"
    names = {1: "saniyede", 60: "dakikada", 3600: "saatte", 86400: "günde"}
    parts = []
    for count, window in limits:
        if window in names:
            prefix = names[window]
        elif window % 86400 == 0:
            prefix = f"{window // 86400} günde"
        elif window % 3600 == 0:
            prefix = f"{window // 3600} saatte"
        else:
            prefix = f"{max(1, window // 60)} dakikada"
        parts.append(f"{prefix} {count}")
    return ", ".join(parts)


@dataclass(frozen=True)
class Tier:
    name: str
    label: str
    limits: List[Limit] = field(default_factory=list)

    @property
    def unlimited(self) -> bool:
        return not self.limits


DEFAULT_TIERS = {
    "standart": {"label": "Standart", "limits": "60/hour;300/day"},
    "sinirsiz": {"label": "Sınırsız", "limits": ""},
}


@dataclass(frozen=True)
class Settings:
    data_dir: str
    secret_key: str
    cookie_secure: bool
    max_upload_bytes: int
    anon_limits: List[Limit]
    tiers: Dict[str, Tier]
    default_tier: str
    max_concurrent_conversions: int
    session_days: int
    login_limits: List[Limit]
    register_limits: List[Limit]
    site_name: str

    @property
    def db_path(self) -> str:
        return os.path.join(self.data_dir, "udfgen.sqlite3")


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "evet")


def _load_tiers() -> Dict[str, Tier]:
    raw = os.environ.get("TIERS_JSON")
    spec = json.loads(raw) if raw else DEFAULT_TIERS
    tiers: Dict[str, Tier] = {}
    for name, value in spec.items():
        if isinstance(value, str):
            value = {"label": name, "limits": value}
        tiers[name] = Tier(name=name, label=value.get("label", name), limits=parse_limits(value.get("limits", "")))
    if not tiers:
        raise ValueError("TIERS_JSON en az bir izin türü içermelidir.")
    return tiers


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    tiers = _load_tiers()
    default_tier = os.environ.get("DEFAULT_TIER", next(iter(tiers)))
    if default_tier not in tiers:
        raise ValueError(f"DEFAULT_TIER={default_tier!r} TIERS_JSON içinde tanımlı değil.")
    secret = os.environ.get("SECRET_KEY", "")
    if len(secret) < 32:
        if _bool("ALLOW_INSECURE_SECRET", False):
            secret = secret or "insecure-development-secret-key-change-me!"
        else:
            raise RuntimeError("SECRET_KEY ortam değişkeni en az 32 karakter olmalıdır (ör. `openssl rand -hex 32`).")
    return Settings(
        data_dir=os.environ.get("DATA_DIR", os.path.join(os.getcwd(), "data")),
        secret_key=secret,
        cookie_secure=_bool("COOKIE_SECURE", True),
        max_upload_bytes=int(float(os.environ.get("MAX_UPLOAD_MB", "20")) * 1024 * 1024),
        anon_limits=parse_limits(os.environ.get("ANON_RATE_LIMIT", "10/hour;30/day")),
        tiers=tiers,
        default_tier=default_tier,
        max_concurrent_conversions=max(1, int(os.environ.get("MAX_CONCURRENT_CONVERSIONS", str(os.cpu_count() or 2)))),
        session_days=int(os.environ.get("SESSION_DAYS", "30")),
        login_limits=parse_limits(os.environ.get("LOGIN_RATE_LIMIT", "10/15minute")),
        register_limits=parse_limits(os.environ.get("REGISTER_RATE_LIMIT", "10/hour")),
        site_name=os.environ.get("SITE_NAME", "UDF Dönüştürücü"),
    )
