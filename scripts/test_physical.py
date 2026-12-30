"""Transient synthetic inputs for the complete CLI contract. Never lab evidence."""

import hashlib
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from check_evidence import ROOT, verify
from observe import QUERIES, validate_sample
from verify_cdi import verify_pair
from verify_operator import read_windows


def sample(when, week="W17", arm="prefix", n=0, replicas=2):
    row = {"week": week, "arm": arm, "utc": when.isoformat(), "state": "complete"}
    for k in QUERIES:
        ids = ["a" * 16, "b" * 16][:replicas]
        value = {
            "kv_ratio": 0.7,
            "gpu_ratio": 0.6,
            "cpu_seconds": n + 0.2,
            "waiting": 5,
            "desired": replicas,
            "available": replicas,
            "hits": n,
            "queries": n * 2,
        }[k]
        if k in ("desired", "available"):
            ids = ["deployment"]
        if k == "gpu_ratio":
            ids = ["f" * 16]
        row[k] = {"ids": ids, "values": [value] * len(ids), "max_age_s": 1}
    return row


def cdi_pair(jit=False):
    """Transient schema exercise. Neither branch describes a hardware run."""
    names = ["nvidia.com/gpu=mig-1"]
    spec = {
        "dirs": ["/etc/cdi", "/var/run/cdi"],
        "source": "nri-edits" if jit else "nvidia-ctk-cdi-list",
        "listed": None if jit else names,
    }
    common = {
        "node": "node-1",
        "image_sha256": hashlib.sha256(b"test image").hexdigest(),
        "runtime": "containerd",
        "handler": "runc",
        "injection": "jit-cdi" if jit else "persistent-cdi",
        "spec": spec,
        "probe": "torch-cuda-tensor",
    }
    return (
        dict(
            common,
            kind="allocated_cdi",
            utc="2025-01-01T00:00:10Z",
            allocated=names,
            resolved=names,
            device_nodes=["/dev/nvidia0", "/dev/nvidiactl"],
            mounts=["libcuda.so.1"],
            access=True,
            probe_result="success",
        ),
        dict(
            common,
            kind="unallocated_cdi",
            utc="2025-01-01T00:00:20Z",
            allocated=[],
            resolved=[],
            device_nodes=[],
            mounts=[],
            access=False,
            probe_result="no-device",
        ),
    )


class TestCDI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = [Path(tmp.name) / f"{i}.json" for i in range(2)]

    def replay(self, granted, denied):
        for path, item in zip(self.paths, (granted, denied)):
            path.write_text(json.dumps(item))
        return verify_pair(*self.paths)

    def test_persistent_and_jit(self):
        for jit in (False, True):
            granted, denied = cdi_pair(jit)
            start, end = self.replay(granted, denied)
            self.assertEqual((end - start).total_seconds(), 10)
            self.replay(granted, dict(denied, probe_result="access-denied"))
            with self.assertRaisesRegex(ValueError, "swapped"):
                self.replay(denied, granted)

    def test_missing_unredacted_or_ambiguous_evidence(self):
        granted, denied = cdi_pair()
        for field in granted:
            incomplete = granted.copy()
            del incomplete[field]
            with self.subTest(missing=field), self.assertRaises(ValueError):
                self.replay(incomplete, denied)
        for mutation in (
            {"raw_pod": "private"},
            {"node": "host.internal"},
            {"handler": ""},
            {"runtime": "unknown"},
            {"injection": "legacy"},
            {"access": 1},
            {"access": False},
            {"probe_result": "no-device"},
            {"resolved": []},
            {"resolved": granted["resolved"] + ["nvidia.com/gpu=2"]},
            {"allocated": granted["allocated"] * 2},
            {"resolved": ["nvidia.com/gpu=GPU-unredacted"]},
            {"device_nodes": ["/dev/nvidiactl"]},
            {"device_nodes": []},
            {"mounts": ["/host/private"]},
            {"mounts": []},
            {"mounts": [{}]},
            {"spec": dict(granted["spec"], listed=["nvidia.com/gpu=2"])},
            {"spec": dict(granted["spec"], dirs=["/home/operator"])},
            {"spec": dict(granted["spec"], token="private")},
            {"utc": "2025-01-01T00:00:10"},
        ):
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.replay(dict(granted, **mutation), denied)
        self.replay(granted, denied)
        text = self.paths[0].read_text()
        self.paths[0].write_text('{"access":false,' + text[1:])
        with self.assertRaisesRegex(ValueError, "duplicate CDI"):
            verify_pair(*self.paths)

    def test_contaminated_or_unmatched_control(self):
        granted, denied = cdi_pair()
        for mutation in (
            {"access": True},
            {"access": 0},
            {"probe_result": "timeout"},
            {"probe": "cuda-memset"},
            {"node": "node-2"},
            {"handler": "nvidia"},
            {"image_sha256": "b" * 64},
            {"spec": dict(denied["spec"], dirs=["/run/cdi"])},
            {k: granted[k] for k in ("allocated", "resolved")},
            {"resolved": granted["resolved"]},
            {"device_nodes": granted["device_nodes"]},
            {"mounts": granted["mounts"]},
        ):
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.replay(granted, dict(denied, **mutation))
        jit_granted, jit_denied = cdi_pair(True)
        with self.assertRaisesRegex(ValueError, "unmatched"):
            self.replay(granted, jit_denied)
        with self.assertRaisesRegex(ValueError, "just-in-time"):
            self.replay(dict(jit_granted, spec=granted["spec"]), jit_denied)


class TestPhysical(unittest.TestCase):
    def test_partial_and_sentinel(self):
        now = datetime.now(UTC)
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

    def test_matched_warm_start(self):
        start = datetime(2025, 1, 1, 0, 1, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "telemetry.jsonl"

            def verify_start(at_start, last=1):
                def make(seconds, replicas):
                    return sample(
                        start + timedelta(seconds=seconds), "W10", "cpu", seconds + 20, replicas
                    )

                rows = [make(-20, 1), make(-10, 1), at_start, make(10, last), make(20, last)]
                path.write_text("\n".join(map(json.dumps, rows)))
                read_windows(path, "W10", "cpu", start, start + timedelta(seconds=9), 1)

            warm = sample(start, "W10", "cpu", 20, 1)
            verify_start(warm)  # no scale event is still a valid observation
            verify_start(warm, 2)
            for invalid in (
                sample(start, "W10", "cpu", 20, 2),
                dict(warm, desired=dict(warm["desired"], values=[2])),
                dict(warm, state="incomplete"),
            ):
                with (
                    self.subTest(state=invalid["state"]),
                    self.assertRaisesRegex(ValueError, "one warm"),
                ):
                    verify_start(invalid, 2)

    def test_physical_gate(self):
        for week in ("W10", "W17"):
            with self.subTest(week=week), tempfile.TemporaryDirectory() as name:
                self.exercise(Path(name).resolve(), week)

    def exercise(self, root, week):
        from test_traffic import fixture

        key = week + "-C"
        (root / "evidence").mkdir()
        rules = json.loads((ROOT / "evidence/contract.json").read_text())
        rec = {
            "issue": key,
            "type": "Benchmark-JSON",
            "scope": "physical-gpu",
            "commit": "1" * 40,
            "predicted_utc": "2025-01-01T00:00:00Z",
            "observed_utc": "2025-01-01T01:00:00Z",
            "prediction": "latency under a second",
            "control": "healthy sample windows",
            "failure": "withdraw the target",
            "restored": "healthy after rollback",
            "command": "isolated test call",
            "teardown": "all workers stopped",
            "redacted": True,
            "teardown_verified": True,
            "artifacts": {},
            "observations": "index.json",
            "operator_windows": [],
            "hardware": {
                "sku": "H100 80 GB",
                "driver": "610.1",
                "cuda": "13.2",
                "engine": "vLLM 0.36.0",
                "allocation": "two MIG slices",
                "gpu_count": 1,
                "precision": "BF16",
                "model_revision": "b968826d9c46dd6066d109eabc6255188de91218",
            },
            "spend": {
                "week_billed_minutes": 50,
                "peak_host_usd_per_hour": 4,
                "week_usd": 4,
                "month_usd": 4,
                "resources_remaining": 0,
                "provider_termination_verified": True,
            },
        }

        def attach(path, content=None):
            if content is not None:
                (root / path).write_text(content)
            rec["artifacts"][path] = hashlib.sha256((root / path).read_bytes()).hexdigest()
            return path

        if week == "W10":
            for item in cdi_pair():
                rec[item["kind"]] = attach(item["kind"] + ".json", json.dumps(item))
        for field in ("control_log", "fault_log"):
            rec[field] = attach(
                field + ".json",
                json.dumps(
                    {
                        "kind": field,
                        "events": [
                            {
                                "utc": "2025-01-01T00:09:00Z",
                                "condition": "unavailable",
                                "values": {"active": 0},
                            },
                            {
                                "utc": "2025-01-01T00:10:00Z",
                                "condition": "restored",
                                "values": {"active": 2},
                            },
                        ],
                    }
                ),
            )
        now = datetime(2025, 1, 1, 0, 1, tzinfo=UTC)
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
                    summary = fixture(root / raw, week, arm, pattern, now, seed=16 + trial)
                    capture = [
                        sample(
                            now + timedelta(seconds=s),
                            week,
                            arm,
                            i,
                            1 if week == "W10" and s <= 0 else 2,
                        )
                        for i, s in enumerate((-10, 0, 10, 20))
                    ]
                    rec["operator_windows"].append(
                        {
                            "arm": arm,
                            "pattern": pattern,
                            "repeat": trial,
                            "traffic": attach(raw),
                            "metrics": attach(
                                base + "-metrics.jsonl", "\n".join(map(json.dumps, capture))
                            ),
                            "backends": attach(
                                base + ".json", json.dumps({"a": summary["completed"] - 1, "b": 1})
                            ),
                            "config_sha256": hashlib.sha256(arm.encode()).hexdigest(),
                            "picker_sha256": hashlib.sha256(base.encode()).hexdigest(),
                        }
                    )
                    for field, unit in (("ttft_p95_ms", "ms"), ("goodput_rps", "req/s")):
                        observations.append(
                            {
                                "raw": raw,
                                "arm": label,
                                "metric": field,
                                "value": summary[field],
                                "unit": unit,
                            }
                        )
                    now += timedelta(seconds=50)
        attach("index.json", json.dumps(observations))

        def check():
            (root / "evidence" / (key + ".json")).write_text(json.dumps(rec))
            # Only ancestry is mocked. The shared contract tests cover a real Git history.
            with patch("check_evidence.subprocess.run"):
                return verify(root, key, rules)

        self.assertTrue(check())
        if week == "W10":
            granted, denied = cdi_pair()
            for mutation, message in (
                ({"kind": "allocated_cdi", "events": [{"x": 1}, {"x": 1}]}, "CDI fields"),
                (dict(granted, utc=rec["predicted_utc"]), "follow prediction"),
                (dict(granted, utc="2025-01-01T00:58:00Z"), "export reserve"),
                (dict(denied, access=True), "negative control"),
                (dict(denied, handler="nvidia"), "unmatched CDI"),
            ):
                path = rec[mutation["kind"]]
                original = (root / path).read_text()
                attach(path, json.dumps(mutation))
                with self.subTest(change=message), self.assertRaisesRegex(ValueError, message):
                    check()
                attach(path, original)
            self.assertTrue(check())
        for log in ("fault_log", "control_log"):
            source = rec[log]
            original = (root / source).read_text()
            for mutation in (
                [{"x": 1}, {"x": 2}],
                list(reversed(json.loads(original)["events"])),
                [dict(e, values={"active": False}) for e in json.loads(original)["events"]],
            ):
                attach(source, json.dumps({"kind": log, "events": mutation}))
                with self.subTest(field=log), self.assertRaisesRegex(ValueError, "incident"):
                    check()
            attach(source, original)
        # The same trace in both repeats looks matched within a pair, yet
        # fails to exercise the second independent repeat.
        trial_two = next(w for w in rec["operator_windows"] if w["repeat"] == 2)
        name = trial_two["traffic"]
        original = (root / name).read_text()
        begin = datetime.fromisoformat(
            next(
                json.loads(line)["start_utc"]
                for line in original.splitlines()
                if json.loads(line)["kind"] == "window"
            )
        )
        for changed in (dict(seed=17), dict(seed=18, rate=3), dict(seed=18, count=10)):
            (root / name).unlink()
            fixture(root / name, week, trial_two["arm"], trial_two["pattern"], begin, **changed)
            attach(name)
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "schedule"):
                check()
        attach(name, original)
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
