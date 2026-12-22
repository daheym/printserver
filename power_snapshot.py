"""Publish printer readings for the dashboard without user or document names."""

import glob
import gzip
import json
import os
import tempfile
import time
from collections import Counter
from pathlib import Path


STATUS = Path("/run/printserver-power/status.json")


def page_counts(printers):
    counts = {}
    totals = {}
    for path in sorted(glob.glob("/var/log/cups/page_log*")):
        try:
            opener = gzip.open if path.endswith(".gz") else open
            with opener(path, "rt", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    parts = line.split()
                    # A quoted PageLogFormat can leave a literal quote before %p.
                    if len(parts) < 7 or not parts[2].isdecimal() or not parts[6].isdecimal():
                        continue
                    printer = parts[0].strip('"')
                    if printer not in printers:
                        continue
                    key = f"{printer}-{parts[2]}"
                    # Current CUPS writes "total N" per job. Older drivers can
                    # emit "page-number copies" once per page instead.
                    if parts[5] == "total":
                        totals[key] = max(totals.get(key, 0), int(parts[6]))
                    elif parts[5].isdecimal():
                        counts[key] = counts.get(key, 0) + int(parts[6])
        except (OSError, EOFError, ValueError):
            continue
    counts.update(totals)
    return counts


def publish(last_job_time, plug_status, unavailable, pending_jobs):
    """Snapshot failures must never interrupt power control."""
    if not STATUS.parent.is_dir():
        return
    try:
        counts = Counter(job["printer"] for job in pending_jobs)
        data = {
            "updated": time.time(), "timers": last_job_time, "pages": page_counts(last_job_time),
            "power": {name: None if name in unavailable else plug_status.get(name)
                      for name in last_job_time},
            "queued": {name: counts[name] for name in last_job_time},
        }
        with tempfile.NamedTemporaryFile("w", dir=STATUS.parent, delete=False) as handle:
            try:
                json.dump(data, handle)
                handle.flush()
                os.fchmod(handle.fileno(), 0o640)
                os.replace(handle.name, STATUS)
            finally:
                Path(handle.name).unlink(missing_ok=True)
    except Exception as error:
        print("Dashboard status unavailable", type(error).__name__, flush=True)


def snapshot():
    try:
        data = json.loads(STATUS.read_text())
        if 0 <= time.time() - data["updated"] < 125:
            return data
    except (OSError, KeyError, ValueError, TypeError):
        pass
    return {}
