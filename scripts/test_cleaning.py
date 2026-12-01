"""Unit tests for the pure cleaning rules — no database needed.

Run:  python -m scripts.test_cleaning

Covers the rules in scripts/cleaning_rules.py: a valid row (with the
scaling and the UCI weekday mapping), each reject rule, and the three
suspect-value decisions (hum 0 -> NULL, atemp 0 -> NULL, windspeed 0
kept). The TA can run this without Docker to see the logic in isolation.
"""
import unittest

from scripts.cleaning_rules import Reject, clean_row

BASE = {
    "instant": "100", "dteday": "2011-03-10", "season": "1", "yr": "0",
    "mnth": "3", "hr": "10", "holiday": "0", "weekday": "4",
    "workingday": "1", "weathersit": "1", "temp": "0.40", "atemp": "0.4091",
    "hum": "0.50", "windspeed": "0.2239", "casual": "10",
    "registered": "20", "cnt": "30",
}
# 2011-03-10 was a Thursday; UCI weekday 4 = Thursday. temp 0.40*41=16.4 C.


def _row(**overrides):
    row = dict(BASE)
    row.update(overrides)
    return row


class TestCleaningRules(unittest.TestCase):
    def test_valid_row_scales_and_types(self):
        clean, flags = clean_row(_row())
        self.assertEqual(clean["instant"], 100)
        self.assertEqual(clean["temp_c"], 16.4)
        self.assertEqual(clean["feels_like_c"], 20.46)  # 0.4091 * 50
        self.assertEqual(clean["humidity_pct"], 50.0)
        self.assertEqual(clean["wind_speed"], 15.0)  # 0.2239 * 67
        self.assertFalse(flags["hum_was_zero"])

    def test_hum_zero_becomes_null_not_rejected(self):
        clean, flags = clean_row(_row(hum="0"))
        self.assertIsNone(clean["humidity_pct"])
        self.assertTrue(flags["hum_was_zero"])

    def test_atemp_zero_becomes_null_not_rejected(self):
        clean, flags = clean_row(_row(atemp="0"))
        self.assertIsNone(clean["feels_like_c"])
        self.assertTrue(flags["atemp_was_zero"])

    def test_windspeed_zero_is_kept(self):
        clean, flags = clean_row(_row(windspeed="0"))
        self.assertEqual(clean["wind_speed"], 0.0)
        self.assertTrue(flags["windspeed_was_zero"])

    def test_missing_value_rejected(self):
        with self.assertRaises(Reject):
            clean_row(_row(casual=""))

    def test_count_mismatch_rejected(self):
        with self.assertRaises(Reject):
            clean_row(_row(cnt="31"))

    def test_negative_count_rejected(self):
        with self.assertRaises(Reject):
            clean_row(_row(casual="-1", cnt="19"))

    def test_out_of_range_rejected(self):
        with self.assertRaises(Reject):
            clean_row(_row(hr="24"))
        with self.assertRaises(Reject):
            clean_row(_row(weathersit="5"))

    def test_weekday_mismatch_rejected(self):
        with self.assertRaises(Reject):
            clean_row(_row(weekday="5"))

    def test_date_mismatch_rejected(self):
        with self.assertRaises(Reject):
            clean_row(_row(mnth="4"))

    def test_bad_date_rejected(self):
        with self.assertRaises(Reject):
            clean_row(_row(dteday="10/03/2011"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
