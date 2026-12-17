"""SQLite persistence layer (/data/mihealth.db) with deduplication."""

from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional


class MiHealthStorage:
    """Thread-safe SQLite storage for Xiaomi Mi Fitness metrics."""

    def __init__(self, db_path: str, tz_offset_hours: int = 8):
        self.db_path = db_path
        self.tz_offset_hours = tz_offset_hours
        self._lock = threading.RLock()
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS body_composition (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    measured_at INTEGER UNIQUE NOT NULL,
                    date TEXT NOT NULL,
                    sid TEXT DEFAULT '',
                    weight_kg REAL NOT NULL,
                    body_fat_pct REAL,
                    bmi REAL,
                    muscle_kg REAL,
                    visceral_fat REAL,
                    water_pct REAL,
                    bmr_kcal REAL,
                    bone_kg REAL,
                    protein_pct REAL,
                    body_age INTEGER,
                    segments_json TEXT DEFAULT '',
                    raw_json TEXT DEFAULT '',
                    updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_body_date ON body_composition(date);

                CREATE TABLE IF NOT EXISTS sleep_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date TEXT NOT NULL,
                    bed_time INTEGER NOT NULL,
                    wake_time INTEGER NOT NULL,
                    duration_min INTEGER NOT NULL,
                    deep_min INTEGER,
                    light_min INTEGER,
                    rem_min INTEGER,
                    awake_min INTEGER,
                    score INTEGER,
                    sid TEXT DEFAULT '',
                    raw_json TEXT DEFAULT '',
                    updated_at INTEGER NOT NULL,
                    UNIQUE(date, bed_time, wake_time)
                );
                CREATE INDEX IF NOT EXISTS idx_sleep_date ON sleep_records(date);

                CREATE TABLE IF NOT EXISTS daily_metrics (
                    date TEXT PRIMARY KEY,
                    steps INTEGER,
                    calories_kcal REAL,
                    distance_m REAL,
                    resting_hr INTEGER,
                    min_hr INTEGER,
                    max_hr INTEGER,
                    avg_hr REAL,
                    raw_json TEXT DEFAULT '',
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sync_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                """
            )

    def upsert_weights(self, records: List[Dict[str, Any]]) -> int:
        if not records:
            return 0
        with self._lock, self._connect() as conn:
            for r in records:
                conn.execute(
                    """
                    INSERT INTO body_composition (
                        measured_at, date, sid, weight_kg, body_fat_pct, bmi,
                        muscle_kg, visceral_fat, water_pct, bmr_kcal, bone_kg,
                        protein_pct, body_age, segments_json, raw_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(measured_at) DO UPDATE SET
                        date = excluded.date,
                        sid = excluded.sid,
                        weight_kg = excluded.weight_kg,
                        body_fat_pct = COALESCE(excluded.body_fat_pct, body_composition.body_fat_pct),
                        bmi = COALESCE(excluded.bmi, body_composition.bmi),
                        muscle_kg = COALESCE(excluded.muscle_kg, body_composition.muscle_kg),
                        visceral_fat = COALESCE(excluded.visceral_fat, body_composition.visceral_fat),
                        water_pct = COALESCE(excluded.water_pct, body_composition.water_pct),
                        bmr_kcal = COALESCE(excluded.bmr_kcal, body_composition.bmr_kcal),
                        bone_kg = COALESCE(excluded.bone_kg, body_composition.bone_kg),
                        protein_pct = COALESCE(excluded.protein_pct, body_composition.protein_pct),
                        body_age = COALESCE(excluded.body_age, body_composition.body_age),
                        segments_json = CASE WHEN excluded.segments_json != '' THEN excluded.segments_json ELSE body_composition.segments_json END,
                        raw_json = excluded.raw_json,
                        updated_at = MAX(excluded.updated_at, body_composition.updated_at)
                    """,
                    (
                        r["measured_at"],
                        r["date"],
                        r.get("sid", ""),
                        r["weight_kg"],
                        r.get("body_fat_pct"),
                        r.get("bmi"),
                        r.get("muscle_kg"),
                        r.get("visceral_fat"),
                        r.get("water_pct"),
                        r.get("bmr_kcal"),
                        r.get("bone_kg"),
                        r.get("protein_pct"),
                        r.get("body_age"),
                        r.get("segments_json", ""),
                        r.get("raw_json", ""),
                        r["updated_at"],
                    ),
                )
        return len(records)

    def upsert_sleeps(self, records: List[Dict[str, Any]]) -> int:
        if not records:
            return 0
        with self._lock, self._connect() as conn:
            for r in records:
                conn.execute(
                    """
                    INSERT INTO sleep_records (
                        date, bed_time, wake_time, duration_min, deep_min,
                        light_min, rem_min, awake_min, score, sid, raw_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(date, bed_time, wake_time) DO UPDATE SET
                        duration_min = MAX(excluded.duration_min, sleep_records.duration_min),
                        deep_min = COALESCE(excluded.deep_min, sleep_records.deep_min),
                        light_min = COALESCE(excluded.light_min, sleep_records.light_min),
                        rem_min = COALESCE(excluded.rem_min, sleep_records.rem_min),
                        awake_min = COALESCE(excluded.awake_min, sleep_records.awake_min),
                        score = COALESCE(excluded.score, sleep_records.score),
                        sid = excluded.sid,
                        raw_json = excluded.raw_json,
                        updated_at = MAX(excluded.updated_at, sleep_records.updated_at)
                    """,
                    (
                        r["date"],
                        r["bed_time"],
                        r["wake_time"],
                        r["duration_min"],
                        r.get("deep_min"),
                        r.get("light_min"),
                        r.get("rem_min"),
                        r.get("awake_min"),
                        r.get("score"),
                        r.get("sid", ""),
                        r.get("raw_json", ""),
                        r["updated_at"],
                    ),
                )
        return len(records)

    def upsert_daily_metrics(self, records: List[Dict[str, Any]]) -> int:
        if not records:
            return 0
        with self._lock, self._connect() as conn:
            for r in records:
                conn.execute(
                    """
                    INSERT INTO daily_metrics (
                        date, steps, calories_kcal, distance_m, resting_hr,
                        min_hr, max_hr, avg_hr, raw_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(date) DO UPDATE SET
                        steps = COALESCE(MAX(excluded.steps, COALESCE(daily_metrics.steps, 0)), daily_metrics.steps),
                        calories_kcal = COALESCE(excluded.calories_kcal, daily_metrics.calories_kcal),
                        distance_m = COALESCE(excluded.distance_m, daily_metrics.distance_m),
                        resting_hr = COALESCE(excluded.resting_hr, daily_metrics.resting_hr),
                        min_hr = COALESCE(excluded.min_hr, daily_metrics.min_hr),
                        max_hr = COALESCE(excluded.max_hr, daily_metrics.max_hr),
                        avg_hr = COALESCE(excluded.avg_hr, daily_metrics.avg_hr),
                        raw_json = CASE WHEN excluded.raw_json != '{}' THEN excluded.raw_json ELSE daily_metrics.raw_json END,
                        updated_at = MAX(excluded.updated_at, daily_metrics.updated_at)
                    """,
                    (
                        r["date"],
                        r.get("steps"),
                        r.get("calories_kcal"),
                        r.get("distance_m"),
                        r.get("resting_hr"),
                        r.get("min_hr"),
                        r.get("max_hr"),
                        r.get("avg_hr"),
                        r.get("raw_json", "{}"),
                        r["updated_at"],
                    ),
                )
        return len(records)

    def set_sync_state(self, key: str, value: Any) -> None:
        now = int(datetime.now(timezone.utc).timestamp())
        raw = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_state (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, raw, now),
            )

    def get_sync_state(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def get_counts(self) -> Dict[str, int]:
        with self._lock, self._connect() as conn:
            w = conn.execute("SELECT COUNT(*) FROM body_composition").fetchone()[0]
            s = conn.execute("SELECT COUNT(*) FROM sleep_records").fetchone()[0]
            d = conn.execute("SELECT COUNT(*) FROM daily_metrics").fetchone()[0]
            return {"weights": int(w), "sleeps": int(s), "daily_metrics": int(d)}

    def get_daily_weights(self, days: int = 30) -> List[Dict[str, Any]]:
        tz = timezone(timedelta(hours=self.tz_offset_hours))
        cutoff = (datetime.now(tz) - timedelta(days=days)).strftime("%Y-%m-%d")
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT date, weight_kg, measured_at
                FROM body_composition
                WHERE date >= ?
                ORDER BY date ASC, measured_at ASC
                """,
                (cutoff,),
            ).fetchall()
        latest_by_day: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            latest_by_day[row["date"]] = {
                "date": row["date"],
                "weight_kg": float(row["weight_kg"]),
                "measured_at": int(row["measured_at"]),
            }
        return [latest_by_day[d] for d in sorted(latest_by_day.keys())]

    def get_latest_raw_samples(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            w = conn.execute(
                "SELECT measured_at, date, raw_json FROM body_composition ORDER BY measured_at DESC LIMIT 1"
            ).fetchone()
            s = conn.execute(
                "SELECT date, duration_min, raw_json FROM sleep_records ORDER BY date DESC, duration_min DESC LIMIT 1"
            ).fetchone()
            d = conn.execute(
                "SELECT date, steps, resting_hr, raw_json FROM daily_metrics ORDER BY date DESC LIMIT 1"
            ).fetchone()

        def _parse(row: Optional[sqlite3.Row]) -> Optional[Any]:
            if not row or not row["raw_json"]:
                return None
            try:
                return json.loads(row["raw_json"])
            except Exception:
                return row["raw_json"]

        return {
            "weight_sample": _parse(w),
            "sleep_sample": _parse(s),
            "daily_sample": _parse(d),
        }

    def get_summary_data(self) -> Dict[str, Any]:
        tz = timezone(timedelta(hours=self.tz_offset_hours))
        today_str = datetime.now(tz).strftime("%Y-%m-%d")
        with self._lock, self._connect() as conn:
            weights = conn.execute(
                """
                SELECT measured_at, date, weight_kg, body_fat_pct, bmi, muscle_kg,
                       visceral_fat, water_pct, bmr_kcal, bone_kg, protein_pct, body_age
                FROM body_composition
                ORDER BY measured_at DESC
                LIMIT 7
                """
            ).fetchall()

            # Deduplicate per day preferring wearable records with real sleep stages
            sleeps_raw = conn.execute(
                """
                SELECT date, bed_time, wake_time, duration_min, deep_min, light_min,
                       rem_min, awake_min, score, sid
                FROM sleep_records
                ORDER BY
                    date DESC,
                    (CASE WHEN COALESCE(rem_min, 0) > 0 OR COALESCE(deep_min, 0) > 0 THEN 1 ELSE 0 END) DESC,
                    (CASE WHEN sid NOT LIKE 'hlth.gen%' THEN 1 ELSE 0 END) DESC,
                    duration_min DESC
                LIMIT 60
                """
            ).fetchall()

            daily_today = conn.execute(
                "SELECT date, steps, calories_kcal, resting_hr, min_hr, max_hr, avg_hr FROM daily_metrics WHERE date = ?",
                (today_str,),
            ).fetchone()
            latest_rhr = conn.execute(
                "SELECT date, resting_hr FROM daily_metrics WHERE resting_hr IS NOT NULL ORDER BY date DESC LIMIT 1"
            ).fetchone()

        sleeps_by_day: Dict[str, sqlite3.Row] = {}
        for row in sleeps_raw:
            if row["date"] not in sleeps_by_day:
                sleeps_by_day[row["date"]] = row
        recent_sleeps_rows = [sleeps_by_day[d] for d in sorted(sleeps_by_day.keys(), reverse=True)[:7]]

        def _fmt_ts(ts: Optional[int], fmt: str = "%Y-%m-%d %H:%M") -> str:
            if not ts:
                return ""
            return datetime.fromtimestamp(int(ts), tz=tz).strftime(fmt)

        latest_w = weights[0] if weights else None
        latest_s = recent_sleeps_rows[0] if recent_sleeps_rows else None

        return {
            "weight_kg": round(float(latest_w["weight_kg"]), 2) if latest_w else None,
            "body_fat_pct": round(float(latest_w["body_fat_pct"]), 1) if latest_w and latest_w["body_fat_pct"] is not None else None,
            "bmi": round(float(latest_w["bmi"]), 1) if latest_w and latest_w["bmi"] is not None else None,
            "muscle_kg": round(float(latest_w["muscle_kg"]), 2) if latest_w and latest_w["muscle_kg"] is not None else None,
            "visceral_fat": round(float(latest_w["visceral_fat"]), 1) if latest_w and latest_w["visceral_fat"] is not None else None,
            "water_pct": round(float(latest_w["water_pct"]), 1) if latest_w and latest_w["water_pct"] is not None else None,
            "bmr_kcal": int(round(float(latest_w["bmr_kcal"]))) if latest_w and latest_w["bmr_kcal"] is not None else None,
            "bone_kg": round(float(latest_w["bone_kg"]), 2) if latest_w and latest_w["bone_kg"] is not None else None,
            "protein_pct": round(float(latest_w["protein_pct"]), 1) if latest_w and latest_w["protein_pct"] is not None else None,
            "body_age": int(latest_w["body_age"]) if latest_w and latest_w["body_age"] is not None else None,
            "weight_measured_at": _fmt_ts(latest_w["measured_at"]) if latest_w else "",
            "recent_weights": [
                {
                    "date": r["date"],
                    "measured_at": _fmt_ts(r["measured_at"]),
                    "weight_kg": round(float(r["weight_kg"]), 2),
                    "body_fat_pct": round(float(r["body_fat_pct"]), 1) if r["body_fat_pct"] is not None else None,
                    "muscle_kg": round(float(r["muscle_kg"]), 2) if r["muscle_kg"] is not None else None,
                }
                for r in weights
            ],
            "sleep_hours": round(float(latest_s["duration_min"]) / 60.0, 2) if latest_s else None,
            "sleep_duration_min": int(latest_s["duration_min"]) if latest_s else None,
            "sleep_deep_min": latest_s["deep_min"] if latest_s else None,
            "sleep_light_min": latest_s["light_min"] if latest_s else None,
            "sleep_rem_min": latest_s["rem_min"] if latest_s else None,
            "sleep_awake_min": latest_s["awake_min"] if latest_s else None,
            "sleep_score": latest_s["score"] if latest_s else None,
            "sleep_date": latest_s["date"] if latest_s else "",
            "sleep_bed_time": _fmt_ts(latest_s["bed_time"], "%H:%M") if latest_s else "",
            "sleep_wake_time": _fmt_ts(latest_s["wake_time"], "%H:%M") if latest_s else "",
            "recent_sleeps": [
                {
                    "date": r["date"],
                    "hours": round(float(r["duration_min"]) / 60.0, 1),
                    "deep_min": r["deep_min"],
                    "light_min": r["light_min"],
                    "rem_min": r["rem_min"],
                    "score": r["score"],
                }
                for r in recent_sleeps_rows
            ],
            "resting_hr": int(latest_rhr["resting_hr"]) if latest_rhr and latest_rhr["resting_hr"] is not None else None,
            "resting_hr_date": latest_rhr["date"] if latest_rhr else "",
            "steps_today": int(daily_today["steps"]) if daily_today and daily_today["steps"] is not None else None,
            "calories_today": round(float(daily_today["calories_kcal"]), 1) if daily_today and daily_today["calories_kcal"] is not None else None,
            "steps_date": today_str,
        }
