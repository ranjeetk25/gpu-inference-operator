#!/usr/bin/env python3
"""Sample a dedicated lab through an existing Prometheus loopback tunnel."""

import argparse
import datetime as dt
import hashlib
import http.client
import json
import math
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

from budget import require, stamp

POOL = '{namespace="lab",pool="dense"}'
DEPLOYMENT = '{namespace="lab",deployment="dense"}'
QUERIES = {
    "waiting": "vllm:num_requests_waiting" + POOL,
    "kv_ratio": "vllm:kv_cache_usage_perc" + POOL,
    "hits": "vllm:prefix_cache_hits_total" + POOL,
    "queries": "vllm:prefix_cache_queries_total" + POOL,
    "desired": "kube_deployment_spec_replicas" + DEPLOYMENT,
    "available": "kube_deployment_status_replicas_available" + DEPLOYMENT,
    "cpu_seconds": 'container_cpu_usage_seconds_total{namespace="lab",container="server",pod=~"dense-.*"}',
    "gpu_ratio": 'DCGM_FI_DEV_GPU_UTIL_RATIO{job="gpu-lab"}',
}


WORKERS = ("waiting", "kv_ratio", "hits", "queries")
SALT = os.urandom(16)


def series_id(name, row):
    if name in WORKERS or name == "cpu_seconds":
        key = "pod"
    elif name == "gpu_ratio":
        key = "UUID"
    else:
        return "deployment"
    label = row["metric"].get(key)
    require(isinstance(label, str) and label, "missing series identity")
    return hashlib.sha256(SALT + label.encode()).hexdigest()[:16]


def validate_metric(name, data):
    values, ids = data["values"], data["ids"]
    age = data["max_age_s"]
    require(type(age) in (float, int) and -2 <= age <= 45, "stale target")
    require(
        isinstance(values, list)
        and isinstance(ids, list)
        and 0 < len(values) == len(ids) == len(set(ids)),
        "duplicate or absent series",
    )
    for key, value in zip(ids, values):
        require(
            type(value) in (int, float) and math.isfinite(value) and 0 <= value < 1e18,
            "invalid value",
        )
        if name in ("gpu_ratio", "kv_ratio"):
            require(value <= 1, "ratio out of range")
        if name in ("desired", "available", "waiting", "queries", "hits"):
            require(int(value) == value, "expected a count")
        if name in ("desired", "available"):
            require(ids == ["deployment"] and value <= 2, "expected one bounded Deployment")
        else:
            require(
                isinstance(key, str)
                and len(key) == 16
                and all(c in "0123456789abcdef" for c in key),
                "use pseudonymous series labels",
            )


def validate_sample(row):
    for name in QUERIES:
        validate_metric(name, row[name])
    live = row["available"]["values"][0]
    workers = set(row["waiting"]["ids"])
    require(len(workers) == live > 0, "incomplete worker series")
    for name in (*WORKERS, "cpu_seconds"):
        require(set(row[name]["ids"]) == workers, "inconsistent worker identities")
    require(row["desired"]["values"][0] in (1, 2), "missing desired capacity")
    if row["week"] == "W17":
        require(live == row["desired"]["values"][0] == 2, "routing needs two fixed workers")
    for worker in workers:
        hits, queries = [row[k]["values"][row[k]["ids"].index(worker)] for k in ("hits", "queries")]
        require(hits <= queries, "cache hits exceed queries")
    return workers


def extract(result, now):
    require(result.get("status") == "success" and not result.get("warnings"), "query incomplete")
    body = result["data"]
    require(body["resultType"] == "vector" and body["result"], "missing series")
    values = []
    for row in body["result"]:
        sampled, value = map(float, row["value"])
        require(math.isfinite(value) and -2 <= now - sampled <= 45, "invalid or stale sample")
        values.append({"timestamp": sampled, "value": value})
    # No hostnames, worker UUIDs, arbitrary labels or error payloads.
    return values


def query(expr, now, name):
    conn = http.client.HTTPConnection("127.0.0.1", 9090, timeout=2)
    try:
        conn.request("GET", "/api/v1/query?" + urlencode({"query": expr, "time": now}))
        resp = conn.getresponse()
        require(resp.status == 200, "invalid Prometheus response")
        result = json.loads(resp.read(1_000_000))
        values = extract(result, now)
        # The sample timestamp of an instant query is its evaluation time.
        # Ask Prometheus for the underlying timestamps separately.
        conn.close()
        conn.request(
            "GET", "/api/v1/query?" + urlencode({"query": "timestamp(" + expr + ")", "time": now})
        )
        resp = conn.getresponse()
        require(resp.status == 200, "cannot verify freshness")
        ts = json.loads(resp.read(1_000_000))
        fresh = extract(ts, now)
        require(len(values) == len(fresh), "series cardinality changed")
        ages = [now - v["value"] for v in fresh]
        require(all(-2 <= age <= 45 for age in ages), "stale target")
        ids = [series_id(name, r) for r in result["data"]["result"]]
        fresh_ids = [series_id(name, r) for r in ts["data"]["result"]]
        require(sorted(ids) == sorted(fresh_ids), "freshness applies to a different target")
        data = {"values": [v["value"] for v in values], "ids": ids, "max_age_s": max(ages)}
        validate_metric(name, data)
        return data
    finally:
        conn.close()


def observe(week, arm, count, path):
    require(os.getenv("GPU_BUDGET_WEEK") == week, "use the budget wrapper")
    end = stamp(os.environ["GPU_BUDGET_END_UTC"]).timestamp()
    require(
        1 <= count <= 360 and time.time() + count * 10 <= end,
        "window outside the workload deadline",
    )
    require(
        arm in {"W10": ("cpu", "queue", "outage"), "W17": ("load", "prefix", "outage")}[week],
        "invalid arm",
    )
    require(path.suffix == ".jsonl", "use a new JSONL file")
    failed = False
    with path.open("x") as out:
        for i in range(count):
            now = time.time()
            require(now + 2 < end, "deadline reached")
            row = {
                "week": week,
                "arm": arm,
                "utc": dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(),
            }
            for name, expr in QUERIES.items():
                try:
                    row[name] = query(expr, now, name)
                except (
                    ValueError,
                    TypeError,
                    OSError,
                    http.client.HTTPException,
                    KeyError,
                    AttributeError,
                ):
                    row[name] = {"error": "unavailable, invalid, or stale"}
                    failed = True
            try:
                validate_sample(row)
                row["state"] = "complete"
            except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                row["state"] = "incomplete"
                failed = True
            print(json.dumps(row, allow_nan=False), file=out, flush=True)
            if i + 1 < count:
                time.sleep(max(0, now + 10 - time.time()))
    require(not failed, "incomplete window, keep the failed trace")


def self_test():
    response = {"status": "success", "data": {"resultType": "vector", "result": []}}
    for series in (
        [],
        [{"value": [1, "1"]}],
        [{"value": [100, "NaN"]}],
        [{"value": [108, "0.75"]}],
    ):
        response["data"]["result"] = series
        try:
            extract(response, 100)
        except ValueError:
            continue
        raise RuntimeError("accepted a missing, stale or invalid sample")
    response["data"]["result"] = [{"value": [100, "0.75"], "metric": {"uuid": "private"}}]
    require(extract(response, 100) == [{"timestamp": 100, "value": 0.75}], "fresh recovery failed")
    print("Local metric parser rejected empty, stale, future and invalid values, then recovered")


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        self_test()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("week", choices=("W10", "W17"))
        parser.add_argument("arm")
        parser.add_argument("count", type=int)
        parser.add_argument("path", type=Path)
        args = parser.parse_args()
        try:
            observe(args.week, args.arm, args.count, args.path)
        except (OSError, KeyError, ValueError) as exc:
            sys.exit(str(exc))
