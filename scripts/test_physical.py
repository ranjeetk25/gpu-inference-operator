"""Transient synthetic inputs for the complete CLI contract. Never lab evidence."""

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from check_evidence import ROOT, verify
from observe import QUERIES, validate_sample


def sample(when, week="W17", arm="prefix", n=0):
    row = {"week": week, "arm": arm, "utc": when.isoformat(), "state": "complete"}
    for k in QUERIES:
        ids = ["a" * 16, "b" * 16]
        value = {
            "kv_ratio": 0.7,
            "gpu_ratio": 0.6,
            "cpu_seconds": n + 0.2,
            "waiting": 5,
            "desired": 2,
            "available": 2,
            "hits": n,
            "queries": n * 2,
        }[k]
        if k in ("desired", "available"):
            ids = ["deployment"]
        if k == "gpu_ratio":
            ids = ["f" * 16]
        row[k] = {"ids": ids, "values": [value] * len(ids), "max_age_s": 1}
    return row


class TestPhysical(unittest.TestCase):
    def test_partial_and_sentinel(self):
        now = datetime.now(timezone.utc)
        validate_sample(sample(now))
        for key, mutate in (
            ("gpu_ratio", lambda v: v.update(values=[9.22e18])),
            ("kv_ratio", lambda v: v.update(values=[1.1, 0.1])),
            ("waiting", lambda v: v.update(ids=["a" * 16], values=[0])),
            ("queries", lambda v: v.update(ids=["a" * 16, "a" * 16])),
            ("cpu_seconds", lambda v: v.update(max_age_s=90)),
        ):
            row = sample(now)
            mutate(row[key])
            with self.subTest(metric=key), self.assertRaises(ValueError):
                validate_sample(row)

    def test_physical_gate(self):
        for week in ("W10", "W17"):
            with self.subTest(week=week), tempfile.TemporaryDirectory() as name:
                self.exercise(Path(name).resolve(), week)

    def exercise(self, root, week):
        from test_traffic import fixture

        key = week + "-C"
        (root / "evidence").mkdir()
        rules = json.loads((ROOT / "evidence/contract.json").read_text())
        rec = dict(
            issue=key,
            type="Benchmark-JSON",
            scope="physical-gpu",
            commit="1" * 40,
            predicted_utc="2025-01-01T00:00:00Z",
            observed_utc="2025-01-01T01:00:00Z",
            prediction="latency under a second",
            control="healthy sample windows",
            failure="withdraw the target",
            restored="healthy after rollback",
            command="isolated test call",
            teardown="all workers stopped",
            redacted=True,
            teardown_verified=True,
            artifacts={},
            observations="index.json",
            operator_windows=[],
            hardware=dict(
                sku="H100 80 GB",
                driver="610.1",
                cuda="13.2",
                engine="vLLM 0.36.0",
                allocation="two MIG slices",
                gpu_count=1,
                precision="BF16",
                model_revision="b968826d9c46dd6066d109eabc6255188de91218",
            ),
            spend=dict(
                week_billed_minutes=50,
                peak_host_usd_per_hour=4,
                week_usd=4,
                month_usd=4,
                resources_remaining=0,
                provider_termination_verified=True,
            ),
        )

        def attach(path, content=None):
            if content is not None:
                (root / path).write_text(content)
            rec["artifacts"][path] = hashlib.sha256((root / path).read_bytes()).hexdigest()
            return path

        logs = ["control_log", "fault_log"]
        if week == "W10":
            logs += ["allocated_cdi", "unallocated_cdi"]
        for field in logs:
            rec[field] = attach(
                field + ".json", json.dumps({"kind": field, "events": [{"state": 1}, {"state": 2}]})
            )
        now = datetime(2025, 1, 1, 0, 1, tzinfo=timezone.utc)
        observations = []
        arms, patterns = (
            (["cpu", "queue"], ["unique"])
            if week == "W10"
            else (["load", "prefix"], ["shared", "unique"])
        )
        for trial in (1, 2):
            for pattern in patterns:
                for arm in arms if trial == 1 else reversed(arms):
                    label = f"{arm}/{pattern}/{trial}"
                    base = label.replace("/", "-")
                    raw = base + ".jsonl"
                    summary = fixture(root / raw, week, arm, pattern, now)
                    capture = [
                        sample(now + timedelta(seconds=s), week, arm, i)
                        for i, s in enumerate((-10, 0, 10, 20))
                    ]
                    rec["operator_windows"].append(
                        dict(
                            arm=arm,
                            pattern=pattern,
                            repeat=trial,
                            traffic=attach(raw),
                            metrics=attach(
                                base + "-metrics.jsonl", "\n".join(map(json.dumps, capture))
                            ),
                            backends=attach(
                                base + ".json", json.dumps({"a": summary["completed"] - 1, "b": 1})
                            ),
                            config_sha256=hashlib.sha256(arm.encode()).hexdigest(),
                            picker_sha256=hashlib.sha256(base.encode()).hexdigest(),
                        )
                    )
                    for field, unit in (("ttft_p95_ms", "ms"), ("goodput_rps", "req/s")):
                        observations.append(
                            dict(raw=raw, arm=label, metric=field, value=summary[field], unit=unit)
                        )
                    now += timedelta(seconds=50)
        attach("index.json", json.dumps(observations))

        def check():
            (root / "evidence" / (key + ".json")).write_text(json.dumps(rec))
            # Only ancestry is mocked. The shared contract tests cover a real Git history.
            with patch("check_evidence.subprocess.run"):
                return verify(root, key, rules)

        self.assertTrue(check())
        observations[0]["value"] += 42
        attach("index.json", json.dumps(observations))
        with self.assertRaisesRegex(ValueError, "unreproducible"):
            check()
        observations[0]["value"] -= 42
        attach("index.json", json.dumps(observations))
        packet = rec["operator_windows"][0]
        if week == "W17":
            old = packet["picker_sha256"]
            packet["picker_sha256"] = rec["operator_windows"][1]["picker_sha256"]
            with self.assertRaisesRegex(ValueError, "stale picker"):
                check()
            packet["picker_sha256"] = old
        series = packet["metrics"]
        rows = [json.loads(s) for s in (root / series).read_text().splitlines()]
        rows[2]["queries"]["values"][1] = 0
        attach(series, "\n".join(map(json.dumps, rows)))
        with self.assertRaisesRegex(ValueError, "hits exceed"):
            check()


if __name__ == "__main__":
    unittest.main()
