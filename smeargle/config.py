"""Runtime settings, read from environment variables."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

MIN_CRAWL_DELAY_SECONDS = 5.0


def _is_placeholder_contact(contact: str) -> bool:
    """The shipped example value (operator@example.invalid) must never reach the IGE; also a
    contact must look like an e-mail address or a URL."""
    c = contact.strip().lower().rstrip("/")
    if c.endswith(".invalid") or "example.invalid" in c:
        return True
    return "@" not in c and not c.startswith(("http://", "https://"))


def _small_int(raw: str, maximum: int) -> int | None:
    """ASCII digits only (leading zeros allowed; no sign, '_' or other digits), 0..maximum;
    None if invalid."""
    if not raw or not all("0" <= c <= "9" for c in raw):
        return None
    value = int(raw)
    return value if value <= maximum else None


def key_file_from_env(env: Mapping[str, str]) -> Path:
    """Key file path: SMEARGLE_KEY_FILE, else <SMEARGLE_DATA_DIR or ./data>/keys.json."""
    raw = (env.get("SMEARGLE_KEY_FILE") or "").strip()
    if raw:
        return Path(raw)
    return Path((env.get("SMEARGLE_DATA_DIR") or "").strip() or "./data") / "keys.json"


def db_path(data_dir: Path | str) -> Path:
    """The SQLite index inside the data directory (crawler and server must agree on it)."""
    return Path(data_dir) / "smeargle.db"


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    crawler_contact: str
    key_file: Path
    public_url: str | None = None
    allowed_hosts: list[str] | None = None
    crawl_delay_seconds: float = 5.0
    rate_limit_per_minute: int = 60
    stale_days: int = 10
    crawl_weekday: int | None = None  # fixed weekly window: 0=Monday..6=Sunday; None = no window
    crawl_hour: int = 3  # UTC hour of the window

    @classmethod
    def from_env(cls, env: Mapping[str, str], *, require_contact: bool = True) -> Settings:
        """`require_contact=False` is for the server process, which never crawls."""
        contact = (env.get("CRAWLER_CONTACT") or "").strip()
        if require_contact and not contact:
            raise ValueError("CRAWLER_CONTACT must be set (contact for the crawler User-Agent)")
        if require_contact and _is_placeholder_contact(contact):
            raise ValueError(
                "CRAWLER_CONTACT is a placeholder (.invalid / example.invalid) or not an e-mail "
                "address or URL; set the operator's real, monitored contact"
            )

        raw_delay = (env.get("CRAWL_DELAY_SECONDS") or "").strip()
        try:
            delay = float(raw_delay) if raw_delay else MIN_CRAWL_DELAY_SECONDS
        except ValueError:
            raise ValueError("CRAWL_DELAY_SECONDS must be a number") from None
        if delay < MIN_CRAWL_DELAY_SECONDS:
            raise ValueError(f"CRAWL_DELAY_SECONDS must be >= {MIN_CRAWL_DELAY_SECONDS:g}")

        data_dir = Path((env.get("SMEARGLE_DATA_DIR") or "").strip() or "./data")
        key_file = key_file_from_env(env)

        hosts_raw = (env.get("ALLOWED_HOSTS") or "").strip() or "localhost:*,127.0.0.1:*"
        hosts = [h.strip() for h in hosts_raw.split(",") if h.strip()]

        rate_raw = (env.get("RATE_LIMIT_PER_MINUTE") or "").strip()
        try:
            rate = int(rate_raw) if rate_raw else 60
        except ValueError:
            raise ValueError("RATE_LIMIT_PER_MINUTE must be an integer") from None
        if rate <= 0:
            raise ValueError("RATE_LIMIT_PER_MINUTE must be > 0")

        stale_raw = (env.get("STALE_DAYS") or "").strip()
        try:
            stale_days = int(stale_raw) if stale_raw else 10
        except ValueError:
            raise ValueError("STALE_DAYS must be an integer") from None
        if stale_days <= 0:
            raise ValueError("STALE_DAYS must be > 0")

        weekday_raw = (env.get("CRAWL_WEEKDAY") or "").strip()
        weekday = _small_int(weekday_raw, 6) if weekday_raw else None
        if weekday_raw and weekday is None:
            raise ValueError("CRAWL_WEEKDAY must be empty or an integer 0..6 (0=Monday)")

        hour_raw = (env.get("CRAWL_HOUR") or "").strip()
        hour = _small_int(hour_raw, 23) if hour_raw else 3
        if hour is None:
            raise ValueError("CRAWL_HOUR must be an integer 0..23 (UTC)")

        return cls(
            data_dir=data_dir,
            crawler_contact=contact,
            key_file=key_file,
            public_url=(env.get("PUBLIC_URL") or "").strip() or None,
            allowed_hosts=hosts,
            crawl_delay_seconds=delay,
            rate_limit_per_minute=rate,
            stale_days=stale_days,
            crawl_weekday=weekday,
            crawl_hour=hour,
        )
