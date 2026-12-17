"""Unit tests for mihealth-bridge core modules."""

import base64
import json
import os
import tempfile
import unittest

from app.ha_exporter import export_ha_summary
from app.mihealth_client import (
    RC4,
    aggregate_daily_metrics,
    decrypt_rc4_response,
    parse_sleep_record,
    parse_weight_record,
    rc4_params,
    signed_nonce,
)
from app.opengym_sync import merge_bodyweight_entries
from app.storage import MiHealthStorage


class CoreTests(unittest.TestCase):
    def test_rc4_roundtrip_and_signature(self) -> None:
        ssecurity = base64.b64encode(b"0123456789abcdef").decode("ascii")
        url = "https://hlth.io.mi.com/app/v1/data/get_fitness_data_by_time"
        signed, s_nonce = rc4_params("POST", url, ssecurity, {"data": '{"key":"weight"}'})
        self.assertIn("signature", signed)
        self.assertIn("_nonce", signed)
        self.assertEqual(signed_nonce(ssecurity, signed["_nonce"]), s_nonce)

        cipher = RC4(base64.b64decode(s_nonce)).init1024().crypt(b'{"code":0,"result":{}}')
        plain = decrypt_rc4_response(s_nonce, base64.b64encode(cipher).decode("ascii"))
        self.assertEqual(plain, '{"code":0,"result":{}}')

    def test_parsers_storage_and_ha_export(self) -> None:
        w_item = {
            "sid": "xiaomi.scales.ms116",
            "time": 1765929600,
            "value": json.dumps(
                {
                    "weight": 72.35,
                    "body_fat_rate": 18.4,
                    "bmi": 22.8,
                    "skeletal_muscle": 33.2,
                    "visceral_fat": 8.0,
                    "water_rate": 58.6,
                    "bmr": 1680,
                    "left_arm_muscle": 3.1,
                }
            ),
        }
        s_main = {
            "sid": "miwear.watch.p62",
            "time": 1765929600,
            "value": json.dumps(
                {
                    "bedtime": 1765900800,
                    "wake_up_time": 1765927800,
                    "duration": 450,
                    "sleep_deep_duration": 110,
                    "sleep_light_duration": 250,
                    "sleep_rem_duration": 90,
                    "sleep_score": 86,
                }
            ),
        }
        s_nap = {
            "sid": "miwear.watch.m66",
            "time": 1765944000,
            "value": json.dumps(
                {
                    "bedtime": 1765944000,
                    "wake_up_time": 1765945800,
                    "duration": 30,
                }
            ),
        }

        pw = parse_weight_record(w_item)
        self.assertIsNotNone(pw)
        assert pw is not None
        self.assertEqual(pw["weight_kg"], 72.35)
        self.assertIn("left_arm_muscle", pw["segments_json"])

        ps_main = parse_sleep_record(s_main)
        ps_nap = parse_sleep_record(s_nap)
        self.assertIsNotNone(ps_main)
        self.assertIsNotNone(ps_nap)
        assert ps_main is not None and ps_nap is not None

        dailies = aggregate_daily_metrics(
            [
                {"sid": "s5", "time": 1765929600, "value": {"steps": 420, "calories": 15}},
                {"sid": "s5", "time": 1765933200, "value": {"steps": 8000, "calories": 295}},
            ],
            [{"time": 1765929600, "value": {"resting_hr": 56}}],
            [{"time": 1765929600, "value": {"bpm": 68}}, {"time": 1765933200, "value": {"bpm": 74}}],
        )
        self.assertEqual(len(dailies), 1)
        self.assertEqual(dailies[0]["steps"], 8420)
        self.assertEqual(dailies[0]["resting_hr"], 56)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "mihealth.db")
            ha_path = os.path.join(tmp, "mihealth_summary.json")
            storage = MiHealthStorage(db_path)
            storage.upsert_weights([pw, pw])
            storage.upsert_sleeps([ps_main, ps_nap])
            storage.upsert_daily_metrics(dailies)

            counts = storage.get_counts()
            self.assertEqual(counts["weights"], 1)
            self.assertEqual(counts["sleeps"], 2)

            summary = export_ha_summary(storage, ha_path, sync_status="ok")
            self.assertEqual(summary["weight_kg"], 72.35)
            # Longest sleep per day wins as main sleep (450 min = 7.5 h)
            self.assertEqual(summary["sleep_hours"], 7.5)
            self.assertTrue(os.path.exists(ha_path))

    def test_opengym_merge_idempotent(self) -> None:
        existing = [{"d": "2026-12-16", "w": 72.5, "t": 1765843200000}]
        new_same = [{"date": "2026-12-16", "weight_kg": 72.52, "measured_at": 1765843200}]
        merged, changed = merge_bodyweight_entries(existing, new_same)
        self.assertEqual(changed, 0)
        self.assertEqual(len(merged), 1)

        new_day = [{"date": "2026-12-17", "weight_kg": 72.1, "measured_at": 1765929600}]
        merged2, changed2 = merge_bodyweight_entries(existing, new_day)
        self.assertEqual(changed2, 1)
        self.assertEqual(len(merged2), 2)
        self.assertEqual(merged2[-1]["w"], 72.1)

    def test_sleep_items_fallback_and_wearable_priority(self) -> None:
        item_stages = {
            "sid": "641725532",
            "time": 1765929600,
            "value": json.dumps(
                {
                    "bedtime": 1765900800,
                    "wake_up_time": 1765927800,
                    "duration": 450,
                    "items": [
                        {"state": 2, "start_time": 1765900800, "end_time": 1765907400},
                        {"state": 3, "start_time": 1765907400, "end_time": 1765924800},
                        {"state": 4, "start_time": 1765924800, "end_time": 1765927800},
                    ],
                }
            ),
        }
        ps_wearable = parse_sleep_record(item_stages)
        self.assertIsNotNone(ps_wearable)
        assert ps_wearable is not None
        self.assertEqual(ps_wearable["deep_min"], 110)
        self.assertEqual(ps_wearable["light_min"], 290)
        self.assertEqual(ps_wearable["rem_min"], 50)

        ps_phone = parse_sleep_record(
            {
                "sid": "hlth.gen_12345",
                "time": 1765929600,
                "value": json.dumps(
                    {
                        "bedtime": 1765899000,
                        "wake_up_time": 1765929000,
                        "duration": 500,
                        "sleep_deep_duration": 0,
                        "sleep_light_duration": 0,
                    }
                ),
            }
        )
        assert ps_phone is not None

        with tempfile.TemporaryDirectory() as tmp:
            storage = MiHealthStorage(os.path.join(tmp, "mihealth.db"))
            storage.upsert_sleeps([ps_phone, ps_wearable])
            summary = storage.get_summary_data()
            self.assertEqual(summary["sleep_duration_min"], 450)
            self.assertEqual(summary["sleep_deep_min"], 110)
            self.assertEqual(summary["sleep_rem_min"], 50)


if __name__ == "__main__":
    unittest.main()
