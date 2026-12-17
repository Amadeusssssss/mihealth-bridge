"""Atomic Home Assistant summary JSON exporter (/ha_config/mihealth_summary.json)."""

from datetime import datetime, timedelta, timezone
import json
import os
from typing import Any, Dict

from .storage import MiHealthStorage


def export_ha_summary(
    storage: MiHealthStorage,
    out_path: str,
    sync_status: str = "ok",
    tz_offset_hours: int = 8,
) -> Dict[str, Any]:
    """Build summary from SQLite and atomically write JSON for Home Assistant."""
    tz = timezone(timedelta(hours=tz_offset_hours))
    summary = storage.get_summary_data()
    summary["sync_status"] = sync_status
    summary["updated_at"] = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")

    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    tmp_path = out_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(tmp_path, 0o644)
    except OSError:
        pass
    os.replace(tmp_path, out_path)
    return summary
