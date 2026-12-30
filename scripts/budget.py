#!/usr/bin/env python3
"""A local deadline guard for an existing, independently expiring rental.

No credentials or provider calls. The operator must verify pricing, expiry,
provider cleanup and actual charges. This module never provisions a host.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IST = timezone(timedelta(hours=5, minutes=30))
CAPS = {'W10': (120, 10, 20), 'W17': (60, 10, 10)}
RESERVE = {'W10': 25, 'W17': 15}
MONTHLY = Decimal("50")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def stamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(dt.utcoffset() == timedelta(0), "use UTC timestamps")
    return dt


def money(value):
    require(type(value) in (int, float, str), "expected an amount")
    amount = Decimal(str(value))
    require(amount.is_finite() and amount >= 0, "amount must be finite and nonnegative")
    return amount


def fingerprint(week):
    h = hashlib.sha256(week.encode())
    for name in ("budget.py", "run.sh", "teardown.sh"):
        h.update((ROOT / "scripts" / name).read_bytes())
    return h.hexdigest()


def rehearse(week):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GPU_")}
    for name in ("run.sh", "teardown.sh", "teardown.sh"):
        subprocess.run([str(ROOT / "scripts" / name)], cwd=ROOT, env=clean, check=True, timeout=300)
    print("Rehearsal fingerprint", fingerprint(week))


def validate(week, lease, now):
    minutes, rate_cap, total_cap = CAPS[week]
    require(lease["week"] == week, "week mismatch")
    require(now.tzinfo is not None, "an aware clock is required")
    require(lease["rehearsal_sha256"] == fingerprint(week), "rehearse these scripts first")
    for check in (
        "independent_expiry_verified",
        "provider_cleanup_tested",
        "exclusive_lab_verified",
    ):
        require(lease[check] is True, "missing attestation for " + check)
    start, end = stamp(lease["started_utc"]), stamp(lease["provider_stop_utc"])
    require(start <= now < end, "lease inactive")
    require(
        start.astimezone(IST).strftime("%Y-%m") == end.astimezone(IST).strftime("%Y-%m"),
        "cross-month sessions require a revised budget",
    )
    require(
        start.astimezone(IST).weekday() != 1 and end.astimezone(IST).weekday() != 1,
        "Tuesday is off",
    )
    quantum = lease["billing_increment_minutes"]
    require(type(quantum) is int and 1 <= quantum <= minutes, "invalid billing increment")
    ticks = (end - start) // timedelta(minutes=quantum)
    if start + timedelta(minutes=ticks * quantum) < end:
        ticks += 1
    billed = ticks * quantum
    require(billed <= minutes, "rounded session exceeds time budget")
    billed_end = (start + timedelta(minutes=billed)).astimezone(IST)
    require(
        start.astimezone(IST).strftime("%Y-%m") == billed_end.strftime("%Y-%m"),
        "cross-month billing after rounding requires a revised budget",
    )
    rate, extras = money(lease["host_usd_per_hour"]), money(lease["extra_ceiling_usd"])
    require(0 < rate <= rate_cap, "hourly ceiling exceeded")
    worst = rate * billed / 60 + extras
    require(worst + money(lease["week_prior_usd"]) <= total_cap, "weekly ceiling exceeded")
    require(worst + money(lease["month_prior_usd"]) <= MONTHLY, "monthly ceiling exceeded")
    require(
        money(lease["month_prior_usd"]) >= money(lease["week_prior_usd"]), "ledger inconsistent"
    )
    prior_min = lease["week_prior_billed_minutes"]
    require(
        type(prior_min) is int and 0 <= prior_min <= minutes - billed, "weekly minutes exceeded"
    )
    reserve = lease["cleanup_minutes"]
    require(
        type(reserve) is int and reserve >= RESERVE[week],
        f"reserve at least {RESERVE[week]} minutes for export and deletion",
    )
    deadline = end - timedelta(minutes=reserve)
    require(deadline > now, "only cleanup time remains")
    return deadline, worst


def load_lease():
    path = Path(os.environ.get("GPU_LEASE", ""))
    require(
        path.is_file() and not path.is_symlink(), "set GPU_LEASE to a private regular JSON file"
    )
    require(not path.resolve().is_relative_to(ROOT), "keep leases outside the repository")
    require(path.stat().st_uid == os.getuid(), "lease owner must be the current user")
    require(not stat.S_IMODE(path.stat().st_mode) & 0o077, "lease must be owner-only")
    return json.loads(path.read_text())


def _cancel(signum, frame):
    raise KeyboardInterrupt


def execute(command, week, deadline):
    env = dict(os.environ, GPU_BUDGET_WEEK=week, GPU_BUDGET_END_UTC=deadline.isoformat())
    seconds = (deadline - datetime.now(timezone.utc)).total_seconds()
    require(seconds > 0, "deadline passed")
    previous = {}
    process = subprocess.Popen(command, env=env, start_new_session=True)
    try:
        for sig in (signal.SIGHUP, signal.SIGTERM):
            previous[sig] = signal.signal(sig, _cancel)
        return process.wait(timeout=seconds)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        print("Stop workload and verify provider termination now.", file=sys.stderr)
        return 124
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        # Stop descendants in the isolated session, including orphaned workers.
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=[*CAPS, "rehearse"])
    parser.add_argument("args", nargs=argparse.REMAINDER)
    opts = parser.parse_args()
    if opts.mode == "rehearse":
        require(len(opts.args) == 1 and opts.args[0] in CAPS, "supply one valid week")
        rehearse(opts.args[0])
        return 0
    deadline, worst = validate(opts.mode, load_lease(), datetime.now(timezone.utc))
    print(f"Maximum planned USD {worst:.2f}. End workloads by {deadline.isoformat()}.", flush=True)
    command = opts.args[1:] if opts.args[:1] == ["--"] else opts.args
    require(command, "supply an existing lab workload")
    return execute(command, opts.mode, deadline)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (
        ArithmeticError,
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        sys.exit(f"Budget guard stopped. {exc}")
