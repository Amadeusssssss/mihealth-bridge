"""Runtime configuration loaded from environment variables."""

from dataclasses import dataclass
import os


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Config:
    """Application configuration."""

    port: int = 8125
    data_dir: str = "/data"
    ha_config_dir: str = "/ha_config"
    ha_summary_filename: str = "mihealth_summary.json"
    xiaomi_region: str = "cn"
    sync_interval_minutes: int = 30
    initial_sync_days: int = 90
    incremental_sync_days: int = 7
    opengym_url: str = ""
    opengym_api_token: str = ""
    opengym_sync_days: int = 30
    tz_offset_hours: int = 8

    @property
    def auth_path(self) -> str:
        return os.path.join(self.data_dir, "auth.json")

    @property
    def db_path(self) -> str:
        return os.path.join(self.data_dir, "mihealth.db")

    @property
    def ha_summary_path(self) -> str:
        return os.path.join(self.ha_config_dir, self.ha_summary_filename)

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            port=_int_env("PORT", 8125),
            data_dir=os.getenv("DATA_DIR", "/data").strip() or "/data",
            ha_config_dir=os.getenv("HA_CONFIG_DIR", "/ha_config").strip() or "/ha_config",
            ha_summary_filename=os.getenv("HA_SUMMARY_FILENAME", "mihealth_summary.json").strip()
            or "mihealth_summary.json",
            xiaomi_region=(os.getenv("XIAOMI_REGION", "cn").strip() or "cn").lower(),
            sync_interval_minutes=max(5, _int_env("SYNC_INTERVAL_MINUTES", 30)),
            initial_sync_days=max(1, _int_env("INITIAL_SYNC_DAYS", 90)),
            incremental_sync_days=max(1, _int_env("INCREMENTAL_SYNC_DAYS", 7)),
            opengym_url=os.getenv("OPENGYM_URL", "").strip().rstrip("/"),
            opengym_api_token=os.getenv("OPENGYM_API_TOKEN", "").strip(),
            opengym_sync_days=max(1, _int_env("OPENGYM_SYNC_DAYS", 30)),
            tz_offset_hours=_int_env("TZ_OFFSET_HOURS", 8),
        )
