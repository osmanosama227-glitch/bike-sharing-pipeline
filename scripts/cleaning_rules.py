"""Pure cleaning rules for Phase 3 — no database, no I/O.

Every rule here is unit-testable (see scripts/test_cleaning.py) and is the
single source of truth for both scripts/clean.py and the documentation in
docs/phase3_notes.md and DATA_QUALITY.md.

Input: one raw row from staging.stg_bike_hourly, all values TEXT (or None).
Output: (cleaned_dict | None, reject_rule | None, flags_dict)

A row is REJECTED only when it cannot be trusted at all. Suspect sensor
values are NOT rejected — they are kept as a row, with the suspect field
set to NULL (hum / atemp) or kept and flagged (windspeed), so no hour
is lost. See the rule table in DATA_QUALITY.md for the justification.
"""
from datetime import date

# UCI data dictionary, docs/data_dictionary.md
SEASON_NAMES = {1: "Spring", 2: "Summer", 3: "Fall", 4: "Winter"}
WEEKDAY_NAMES = {
    0: "Sunday", 1: "Monday", 2: "Tuesday", 3: "Wednesday",
    4: "Thursday", 5: "Friday", 6: "Saturday",  # UCI: 0 = Sunday
}
WEATHER_LABELS = {1: "Clear", 2: "Mist", 3: "Light rain", 4: "Heavy rain"}

DOMAINS = {
    "season": (1, 4), "yr": (0, 1), "mnth": (1, 12), "hr": (0, 23),
    "holiday": (0, 1), "weekday": (0, 6), "workingday": (0, 1),
    "weathersit": (1, 4),
}

# Scaling from the UCI dictionary: normalised values back to real units.
SCALE = {"temp": 41.0, "atemp": 50.0, "hum": 100.0, "windspeed": 67.0}

EXPECTED_COLUMNS = [
    "instant", "dteday", "season", "yr", "mnth", "hr", "holiday",
    "weekday", "workingday", "weathersit", "temp", "atemp", "hum",
    "windspeed", "casual", "registered", "cnt",
]


class Reject(Exception):
    """Raised with the rule name when a row must be rejected, not cleaned."""

    def __init__(self, rule: str):
        super().__init__(rule)
        self.rule = rule


def _is_blank(value):
    return value is None or (isinstance(value, str) and value.strip() == "")


def _parse_int(value, field):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        raise Reject("invalid_type:%s" % field)


def _parse_float(value, field):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        raise Reject("invalid_type:%s" % field)


def _parse_date(value):
    text = str(value).strip()
    parts = text.split("-")
    if len(parts) != 3:
        raise Reject("invalid_type:dteday")
    try:
        return date(int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        raise Reject("invalid_type:dteday")


def clean_row(row):
    """Clean one raw staging row. Returns (cleaned, flags).

    cleaned is a dict with typed values matching staging.clean_bike_hourly.
    flags records the suspect-value decisions for this row.
    Raises Reject(rule) when the row must go to audit.rejected_records.
    """
    # R1 — missing values: any blank field rejects the row.
    for col in EXPECTED_COLUMNS:
        if _is_blank(row.get(col)):
            raise Reject("missing_value:%s" % col)

    # R2/R3 — types: dteday must be YYYY-MM-DD, everything else numeric.
    dteday = _parse_date(row["dteday"])
    nums = {}
    for col in ("instant", "season", "yr", "mnth", "hr", "holiday",
                "weekday", "workingday", "weathersit", "casual",
                "registered", "cnt"):
        nums[col] = _parse_int(row[col], col)
    floats = {}
    for col in ("temp", "atemp", "hum", "windspeed"):
        floats[col] = _parse_float(row[col], col)

    # R4 — documented domains (season 1-4, hr 0-23, weathersit 1-4, ...).
    for col, (lo, hi) in DOMAINS.items():
        if not lo <= nums[col] <= hi:
            raise Reject("out_of_range:%s" % col)
    for col, value in floats.items():
        if not 0.0 <= value <= 1.0:
            raise Reject("out_of_range:%s" % col)

    # R5 — counts: no negatives, and cnt must equal casual + registered.
    if nums["casual"] < 0 or nums["registered"] < 0 or nums["cnt"] < 0:
        raise Reject("negative_count")
    if nums["cnt"] != nums["casual"] + nums["registered"]:
        raise Reject("count_mismatch")

    # R6 — date consistency: yr/mnth must match dteday, and the UCI
    # weekday (0=Sunday) must match the calendar weekday.
    # Python: Monday=0..Sunday=6, so UCI weekday = (python_weekday + 1) % 7.
    if nums["yr"] + 2011 != dteday.year or nums["mnth"] != dteday.month:
        raise Reject("date_mismatch")
    if nums["weekday"] != (dteday.weekday() + 1) % 7:
        raise Reject("weekday_mismatch")
    # workingday must be 1 only on a non-weekend, non-holiday day.
    is_weekend = nums["weekday"] in (0, 6)
    if nums["workingday"] == 1 and (is_weekend or nums["holiday"] == 1):
        raise Reject("workingday_mismatch")
    if nums["workingday"] == 0 and not (is_weekend or nums["holiday"] == 1):
        raise Reject("workingday_mismatch")

    # R7 — suspect sensor values (flag, do not reject):
    # hum = 0 on all 22 rows of 2011-03-10, while temp is 14-18 C and
    # neighbouring days have hum 0.3-0.6: a sensor fault, set to NULL.
    # atemp = 0 in 2 rows on 2011-01-22, neighbours 0.015-0.03: NULL.
    # windspeed = 0 in 2,180 rows (12.5%): physically plausible as calm,
    # and nulling it would delete an eighth of the data, so KEEP 0.0.
    hum_was_zero = floats["hum"] == 0.0
    atemp_was_zero = floats["atemp"] == 0.0 and floats["temp"] > 0.0
    windspeed_was_zero = floats["windspeed"] == 0.0

    cleaned = {
        "instant": nums["instant"],
        "dteday": dteday,
        "season": nums["season"],
        "yr": nums["yr"],
        "mnth": nums["mnth"],
        "hr": nums["hr"],
        "holiday": nums["holiday"] == 1,
        "weekday": nums["weekday"],
        "workingday": nums["workingday"] == 1,
        "weathersit": nums["weathersit"],
        "temp_c": round(floats["temp"] * SCALE["temp"], 2),
        "feels_like_c": None if atemp_was_zero else round(floats["atemp"] * SCALE["atemp"], 2),
        "humidity_pct": None if hum_was_zero else round(floats["hum"] * SCALE["hum"], 2),
        "wind_speed": round(floats["windspeed"] * SCALE["windspeed"], 2),
        "casual": nums["casual"],
        "registered": nums["registered"],
        "cnt": nums["cnt"],
        "hum_was_zero": hum_was_zero,
        "atemp_was_zero": atemp_was_zero,
        "windspeed_was_zero": windspeed_was_zero,
    }
    flags = {
        "hum_was_zero": hum_was_zero,
        "atemp_was_zero": atemp_was_zero,
        "windspeed_was_zero": windspeed_was_zero,
    }
    return cleaned, flags
