"""Replay the measured windows of a W10/W17 evidence packet offline."""

import json
import math
import re

from budget import CAPS, RESERVE, require, stamp
from observe import WORKERS, validate_sample
from verify_cdi import verify_pair


def read_windows(path, week, arm, start, end, gpu_count):
    # Samples retain their original timestamps even during a failed scrape.
    previous, last, workers = {}, None, set()
    first = None
    valid = missing = 0
    hits = queries = 0
    for line in path.read_text().splitlines():
        row = json.loads(line)
        require(row["week"] == week and row["arm"] == arm, "mixed telemetry")
        when = stamp(row["utc"])
        require(
            last is None or 0 < (when - last).total_seconds() <= 20, "duplicate or missing samples"
        )
        last = when
        require(row["state"] in ("complete", "incomplete"), "unknown telemetry state")
        if row["state"] == "incomplete":
            # Deployment changes can briefly mask a scrape. Keep them visible.
            require(week == "W10", "two stable workers are required")
            missing += 1
            previous = {}
            continue
        current = validate_sample(row)
        require(len(row["gpu_ratio"]["ids"]) == gpu_count, "physical series count mismatch")
        if week == "W17":
            require(not workers or workers == current, "worker replacement")
        if not first:
            first = when
        workers = current
        for worker in current:
            counters = [
                row[k]["values"][row[k]["ids"].index(worker)] for k in (*WORKERS[2:], "cpu_seconds")
            ]
            if worker in previous:
                h, q, cpu = (new - old for old, new in zip(previous[worker], counters))
                require(0 <= h <= q and cpu >= 0, "reset or inconsistent counter delta")
                hits += h
                queries += q
            previous[worker] = counters
        valid += 1
    require(missing <= 2 and missing * 4 <= valid, "excessive telemetry gaps")
    require(valid >= 3 and first <= start and last >= end, "telemetry does not bracket traffic")
    require(row["state"] == "complete", "capture a complete final sample")
    return {"cache_hits": hits, "cache_queries": queries, "start": first, "end": last}


def verify(root, key, record):
    from traffic import replay

    week = key[:3]
    require(key in ("W10-C", "W17-C"), "unexpected operator measurement")
    arms, patterns = (
        (("cpu", "queue"), ("unique",))
        if week == "W10"
        else (("load", "prefix"), ("shared", "unique"))
    )
    windows = record["operator_windows"]
    require(
        isinstance(windows, list) and len(windows) == 4 * len(patterns),
        "two complete pairs per pattern",
    )
    indexed = json.loads((root / record["observations"]).read_text())
    first = last = None
    traces, revisions = {}, {}
    seen, picker_ids, paths = set(), set(), set()
    order = {k: [] for k in patterns}

    def attached(name):
        require(name in record["artifacts"] and name not in paths, "unhashed or reused capture")
        paths.add(name)
        return root / name

    for w in windows:
        arm, pattern, trial = w["arm"], w["pattern"], w["repeat"]
        require(
            arm in arms and pattern in patterns and type(trial) is int and trial in (1, 2),
            "unexpected cell",
        )
        label = f"{arm}/{pattern}/{trial}"
        require(label not in seen, "duplicate cell")
        seen.add(label)
        order[pattern].append((trial, arm))
        result = replay(attached(w["traffic"]), week, arm, pattern)
        start, end = stamp(result["start_utc"]), stamp(result["end_utc"])
        require(start < end, "nonpositive window")
        require(
            traces.setdefault((trial, pattern), result["trace_sha256"]) == result["trace_sha256"],
            "unmatched arrivals",
        )
        m = read_windows(
            attached(w["metrics"]), week, arm, start, end, record["hardware"]["gpu_count"]
        )
        require(last is None or last < m["start"], "overlap or order violation")
        first = first or m["start"]
        last = m["end"]
        endpoints = json.loads(attached(w["backends"]).read_text())
        require(isinstance(endpoints, dict) and 1 <= len(endpoints) <= 2, "need backend counts")
        require(
            all(k in ("a", "b") and type(n) is int and n >= 0 for k, n in endpoints.items()),
            "use sanitized backend counts",
        )
        require(sum(endpoints.values()) == result["completed"] > 0, "backend attribution mismatch")
        if week == "W17":
            require(len(endpoints) == 2, "include zero-count endpoint")
            config = w["config_sha256"]
            picker = w["picker_sha256"]
            require(
                all(re.fullmatch("[0-9a-f]{64}", s) for s in (picker, config)),
                "hash active rollout identities",
            )
            require(
                revisions.setdefault(arm, config) == config and picker not in picker_ids,
                "changed config or stale picker",
            )
            picker_ids.add(picker)
        for field, unit in (("ttft_p95_ms", "ms"), ("goodput_rps", "req/s")):
            rows = [r for r in indexed if r["arm"] == label and r["metric"] == field]
            require(
                len(rows) == 1
                and rows[0]["unit"] == unit
                and rows[0]["raw"] == w["traffic"]
                and math.isclose(rows[0]["value"], result[field], rel_tol=1e-6, abs_tol=1e-6),
                f"unreproducible {field} for {label}",
            )
    for sequence in order.values():
        require(
            [r[0] for r in sequence] == [1, 1, 2, 2] and sequence[0][1] == sequence[-1][1],
            "alternate control order",
        )
    require(week == "W10" or len(set(revisions.values())) == 2, "identical scorer configurations")
    if week == "W10":
        cdi_start, cdi_end = verify_pair(
            attached(record["allocated_cdi"]), attached(record["unallocated_cdi"])
        )
        first, last = min(first, cdi_start), max(last, cdi_end)
    require(
        stamp(record["predicted_utc"]) < first <= last <= stamp(record["observed_utc"]),
        "captures must follow prediction and precede final observation",
    )
    minutes = min(record["spend"]["week_billed_minutes"], CAPS[week][0] - RESERVE[week])
    require((last - first).total_seconds() <= minutes * 60, "measurement invades export reserve")
    # Structural validation cannot establish the provenance of a trace. Review
    # the fault timeline and corroborating rollout and device details separately.
    for field in ("fault_log", "control_log"):
        body = json.loads(attached(record[field]).read_text())
        require(
            isinstance(body, dict)
            and body.get("kind") == field
            and isinstance(body.get("events"), list)
            and len(body["events"]) >= 2
            and all(isinstance(v, dict) and v for v in body["events"])
            and any(v != body["events"][0] for v in body["events"][1:]),
            "missing redacted observations for " + field,
        )
    return True
