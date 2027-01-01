"""Usage counters, overall and per day, kept in a JSON file so they survive restarts.

Run `python stats.py` from Backend/ to print today, 7 days, 30 days and overall.
"""

import atexit
import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

STATS_PATH = os.path.join("db", "stats.json")
USERS_DATABASE = os.path.join("db", "users.db")

METRICS = (
    "users_signed_up",
    "questions_generated",
    "questions_answered",
    "flashcards_made",
    "flashcard_decks_made",
    "summaries_made",
    "custom_prompts_asked",
    "total_interactions",
)

# Days run midnight to midnight in Bahrain, whatever the server's clock is set to
LOCAL_TIME = timezone(timedelta(hours=3))

# Length of each period in days, counting today
PERIODS = {"today": 1, "last_7_days": 7, "last_30_days": 30}

# Requests run on worker threads, so read-modify-write must be serialised
_LOCK = threading.Lock()

# Counts wait here and reach the file in batches, as a write per request was slow
FLUSH_SECONDS = 2
_pending = {}
_pending_active = set()
_PENDING_LOCK = threading.Lock()
_flusher_started = False


def _read():
    try:
        with open(STATS_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{STATS_PATH} does not hold a JSON object")
    daily = data.get("daily", {})
    if not isinstance(daily, dict) or not all(isinstance(day, dict) for day in daily.values()):
        raise ValueError(f"{STATS_PATH} has damaged daily counts")
    return data


def _today():
    return datetime.now(LOCAL_TIME).date()


def _write(data):
    os.makedirs(os.path.dirname(STATS_PATH) or ".", exist_ok=True)
    temp_path = STATS_PATH + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)
        f.flush()
        os.fsync(f.fileno())
    # Swapping the file in means a crash mid-write can't leave it half written
    os.replace(temp_path, STATS_PATH)


def record(metric: str, amount: int = 1):
    """Add to a counter. Errors are logged, never raised, so stats can't break a request."""
    if amount <= 0:
        return
    with _PENDING_LOCK:
        _pending[metric] = _pending.get(metric, 0) + amount
    _start_flusher()


def record_active(student_id: int):
    """Note that a student used the app today. Only the account ID is kept."""
    with _PENDING_LOCK:
        _pending_active.add(student_id)
    _start_flusher()


def flush():
    """Write the waiting counts to the file."""
    with _LOCK:
        with _PENDING_LOCK:
            waiting = dict(_pending)
            _pending.clear()
            active = set(_pending_active)
            _pending_active.clear()
        if not waiting and not active:
            return
        try:
            data = _read()
            today = data.setdefault("daily", {}).setdefault(_today().isoformat(), {})
            for metric, amount in waiting.items():
                data[metric] = int(data.get(metric, 0)) + amount
                today[metric] = int(today.get(metric, 0)) + amount
            seen = set(today.get("active_users", []))
            # Status checks repeat every few seconds, so skip writes that change nothing
            if not waiting and active <= seen:
                return
            if active:
                today["active_users"] = sorted(seen | active)
            _write(data)
        # A corrupt file is left alone rather than overwritten with fresh zeros
        except (OSError, ValueError, TypeError):
            logging.exception("Could not record usage stats %s", waiting)


def _flush_forever():
    while True:
        time.sleep(FLUSH_SECONDS)
        flush()


def _start_flusher():
    global _flusher_started
    with _PENDING_LOCK:
        if _flusher_started:
            return
        _flusher_started = True
    threading.Thread(target=_flush_forever, daemon=True).start()
    # Saves the last couple of seconds when the server stops
    atexit.register(flush)


def count_current_users():
    """Accounts that exist right now, unlike users_signed_up which never goes down."""
    try:
        database = sqlite3.connect(USERS_DATABASE)
        try:
            return database.execute("SELECT COUNT(*) FROM STUDENTS").fetchone()[0]
        finally:
            database.close()
    except sqlite3.Error:
        logging.exception("Could not count current users")
        return None


def _period_totals(daily, days):
    # ISO dates sort in date order, so they can be compared as text
    first_day = (_today() - timedelta(days=days - 1)).isoformat()
    recent = [counts for day, counts in daily.items() if day >= first_day]
    totals = {metric: sum(int(counts.get(metric, 0)) for counts in recent) for metric in METRICS}
    # A student active on several days still counts once
    active = {uid for counts in recent for uid in counts.get("active_users", [])}
    totals["active_users"] = len(active)
    return totals


def get_all():
    """Overall totals, with the same counters for each recent period under "periods"."""
    flush()
    with _LOCK:
        data = _read()
    totals = {metric: int(data.get(metric, 0)) for metric in METRICS}
    totals["users_current"] = count_current_users()
    daily = data.get("daily", {})
    totals["periods"] = {name: _period_totals(daily, days) for name, days in PERIODS.items()}
    return totals


def print_table():
    """Print every counter with a column for each period."""
    totals = get_all()
    columns = [*totals.pop("periods").values(), totals]
    print(f"{'':<24}{'Today':>10}{'7 days':>10}{'30 days':>10}{'Overall':>10}")
    for name in ("active_users", "users_current", *METRICS):
        # Some counters only make sense for a period, or only overall
        values = ["-" if column.get(name) is None else column[name] for column in columns]
        print(f"{name:<24}" + "".join(f"{value:>10}" for value in values))


if __name__ == "__main__":
    print_table()
