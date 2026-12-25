"""Append skipped or failed items to CSV logs in data/processed/logs/.

One CSV per log name (e.g. downloads.csv). Each row records when it happened,
which step, which item (a URL, file or ticker), whether it was skipped or
failed, and why. Open the CSV in Excel or pandas to audit a run.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from src import config

LOG_COLUMNS: list[str] = ["timestamp_utc", "step", "item", "status", "reason"]


def log_issue(log_name: str, step: str, item: str, status: str, reason: str) -> Path:
    """Append one row to data/processed/logs/<log_name>.csv and return the file path.

    status should be "skipped" (deliberately not done, e.g. already cached),
    "failed" (tried and did not work), "kept" (used, but something looks odd) or
    "retried" (one attempt failed and the request is being tried again).
    """
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = config.LOG_DIR / f"{log_name}.csv"
    is_new_file = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if is_new_file:
            writer.writerow(LOG_COLUMNS)
        timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        writer.writerow([timestamp, step, item, status, reason])
    return path
