"""macOS launchd scheduling: collection N times a day + weekly report, at WIB times converted to local time.

launchd runs a missed job once when the Mac wakes up, so a sleeping laptop catches up automatically.
"""
from __future__ import annotations

import plistlib
import subprocess
import sys
from datetime import datetime, time
from pathlib import Path

from .config import DATA_DIR, ROOT, WIB, settings

AGENTS = Path.home() / "Library" / "LaunchAgents"
LABEL_COLLECT = "com.idft.collect"
LABEL_REPORT = "com.idft.weekly-report"


def _local(hhmm: str, weekday: int | None = None) -> dict:
    """WIB 'HH:MM' (and optional Monday=0 weekday) -> launchd StartCalendarInterval in local time."""
    h, m = map(int, hhmm.split(":"))
    today = datetime.now(WIB).date()
    if weekday is not None:  # pick a date in WIB with the right weekday
        from datetime import timedelta
        today = today + timedelta(days=(weekday - today.weekday()) % 7)
    local = datetime.combine(today, time(h, m), tzinfo=WIB).astimezone()
    entry = {"Hour": local.hour, "Minute": local.minute}
    if weekday is not None:
        entry["Weekday"] = (local.weekday() + 1) % 7  # launchd: 0=Sunday
    return entry


def _plist(label: str, args: list[str], intervals: list[dict]) -> dict:
    logs = DATA_DIR / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return {
        "Label": label,
        "ProgramArguments": [sys.executable, "-m", "idft", *args],
        "WorkingDirectory": str(ROOT),
        "StartCalendarInterval": intervals,
        "StandardOutPath": str(logs / f"{label}.log"),
        "StandardErrorPath": str(logs / f"{label}.err.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
    }


def install() -> list[str]:
    sch = settings()["schedule"]
    times = sch["collect_times_wib"]
    if not 1 <= len(times) <= 6:
        raise ValueError("collect_times_wib should have 2~5 entries")
    AGENTS.mkdir(parents=True, exist_ok=True)
    wr = sch["weekly_report_wib"]
    jobs = {
        LABEL_COLLECT: _plist(LABEL_COLLECT, ["collect"], [_local(t) for t in times]),
        LABEL_REPORT: _plist(LABEL_REPORT, ["report"], [_local(wr["time"], wr["weekday"])]),
    }
    done = []
    for label, pl in jobs.items():
        path = AGENTS / f"{label}.plist"
        subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
        with open(path, "wb") as f:
            plistlib.dump(pl, f)
        subprocess.run(["launchctl", "load", str(path)], check=True)
        when = ", ".join(f"{i.get('Weekday', '*')}/{i['Hour']:02d}:{i['Minute']:02d}" for i in pl["StartCalendarInterval"])
        done.append(f"{label}: {path} (local time {when})")
    return done


def uninstall() -> list[str]:
    out = []
    for label in (LABEL_COLLECT, LABEL_REPORT):
        path = AGENTS / f"{label}.plist"
        if path.exists():
            subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
            path.unlink()
            out.append(f"removed {path}")
    return out


def status() -> str:
    r = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
    lines = [ln for ln in r.stdout.splitlines() if "com.idft" in ln]
    return "\n".join(lines) or "not installed"
