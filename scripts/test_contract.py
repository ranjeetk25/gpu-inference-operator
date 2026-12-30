#!/usr/bin/env python3
"""Only local, synthetic pass/fail tests, never evidence."""

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import budget
from check_evidence import regular, verify


class ContractTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.week = next(iter(budget.CAPS))
        self.now = datetime(2027, 1, 9, 4, tzinfo=timezone.utc)
        self.lease = dict(
            week=self.week,
            started_utc=self.now.isoformat(),
            provider_stop_utc=(self.now + timedelta(minutes=30)).isoformat(),
            rehearsal_sha256=budget.fingerprint(self.week),
            billing_increment_minutes=1,
            independent_expiry_verified=True,
            provider_cleanup_tested=True,
            exclusive_lab_verified=True,
            host_usd_per_hour=2,
            extra_ceiling_usd=0,
            cleanup_minutes=budget.RESERVE[self.week],
            week_prior_usd=0,
            month_prior_usd=0,
            week_prior_billed_minutes=0,
        )

    def test_caps(self):
        end, worst = budget.validate(self.week, self.lease, self.now)
        self.assertEqual(
            (self.now + timedelta(minutes=30 - budget.RESERVE[self.week]), 1), (end, worst)
        )
        for k, v in dict(
            week="X",
            rehearsal_sha256="x",
            billing_increment_minutes=999,
            week_prior_usd=999,
            week_prior_billed_minutes=600,
            host_usd_per_hour=999,
            extra_ceiling_usd=99,
            independent_expiry_verified=False,
            provider_cleanup_tested=False,
            exclusive_lab_verified=False,
            cleanup_minutes=5,
            month_prior_usd="49.99",
        ).items():
            with self.subTest(k=k), self.assertRaises(ValueError):
                budget.validate(self.week, dict(self.lease, **{k: v}), self.now)

    def test_reserve_by_week(self):
        for week, minutes in budget.RESERVE.items():
            lease = dict(
                self.lease,
                week=week,
                rehearsal_sha256=budget.fingerprint(week),
                cleanup_minutes=minutes,
            )
            with self.subTest(week=week):
                end, _ = budget.validate(week, lease, self.now)
                self.assertEqual(end, self.now + timedelta(minutes=30 - minutes))
                with self.assertRaisesRegex(ValueError, "reserve"):
                    budget.validate(week, dict(lease, cleanup_minutes=minutes - 1), self.now)
                with self.assertRaisesRegex(ValueError, "cleanup time"):
                    budget.validate(week, lease, end)

    def test_billing_rounding_at_ist_month_boundary(self):
        # Sunday 23:28 IST. A provider stop at 23:59 is still billed through 00:28.
        start = datetime(2027, 1, 31, 17, 58, tzinfo=timezone.utc)
        lease = dict(
            self.lease,
            started_utc=start.isoformat(),
            provider_stop_utc=(start + timedelta(minutes=31)).isoformat(),
            billing_increment_minutes=60,
            month_prior_usd=24,
        )
        with self.assertRaisesRegex(ValueError, "cross-month"):
            budget.validate(self.week, lease, start)
        lease["billing_increment_minutes"] = 1
        budget.validate(self.week, lease, start)

    def test_expiry_and_rounding(self):
        limit = budget.CAPS[self.week][0]
        self.lease.update(
            billing_increment_minutes=limit - 1,
            provider_stop_utc=(self.now + timedelta(minutes=limit)).isoformat(),
        )
        with self.assertRaisesRegex(ValueError, "rounded"):
            budget.validate(self.week, self.lease, self.now)
        with self.assertRaisesRegex(ValueError, "inactive"):
            budget.validate(self.week, self.lease, self.now + timedelta(hours=5))
        tue = self.now + timedelta(days=3)
        self.lease.update(
            started_utc=tue.isoformat(), provider_stop_utc=(tue + timedelta(minutes=30)).isoformat()
        )
        with self.assertRaisesRegex(ValueError, "Tuesday"):
            budget.validate(self.week, self.lease, tue)

    def test_deadline_and_children(self):
        # The guard owns only the local foreground process group. A lease still
        # needs an independent provider expiry.
        marker = self.root / "worker"
        cmd = [
            sys.executable,
            "-c",
            "import os,pathlib,sys,time; "
            "pathlib.Path(sys.argv[1]).write_text(os.environ['GPU_BUDGET_WEEK']); "
            "time.sleep(60)",
            str(marker),
        ]
        deadline = datetime.now(timezone.utc) + timedelta(seconds=1)
        with contextlib.redirect_stderr(io.StringIO()) as warning:
            self.assertEqual(budget.execute(cmd, self.week, deadline), 124)
        self.assertIn("verify provider termination", warning.getvalue())
        self.assertEqual(marker.read_text(), self.week)
        with self.assertRaisesRegex(ValueError, "passed"):
            budget.execute(cmd, self.week, self.now - timedelta(days=10000))

    def test_lease_permissions(self):
        from unittest.mock import patch

        path = self.root / "lease.json"
        path.write_text(json.dumps(self.lease))
        with patch.dict(os.environ, GPU_LEASE=str(path)):
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "owner-only"):
                budget.load_lease()
            path.chmod(0o600)
            self.assertEqual(budget.load_lease(), self.lease)
            alias = self.root / "indirect"
            alias.symlink_to(path)
            with patch.dict(os.environ, GPU_LEASE=str(alias)):
                with self.assertRaisesRegex(ValueError, "regular"):
                    budget.load_lease()

    def test_paths(self):
        (self.root / "empty").touch()
        (self.root / "log").write_text("fixture")
        (self.root / "link").symlink_to(self.root / "log")
        for bad in ("", "missing", "../log", "empty", "link", "/tmp", ".git/config"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                regular(self.root, bad)

    def test_packet(self):
        def git(*args):
            return subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                cwd=self.root,
                text=True,
            ).strip()

        git("init", "-q")
        git("commit", "--allow-empty", "-qm", "temporary fixture")
        (self.root / "evidence").mkdir()
        path = self.root / "evidence/T.json"
        log = self.root / "raw.log"
        log.write_text("synthetic local contract test")
        rules = {"T": {"scope": "local", "type": "Code+Tests", "required": ["raw.log"]}}
        record = dict(
            commit=git("rev-parse", "HEAD"),
            issue="T",
            type="Code+Tests",
            scope="local",
            prediction="reject stale writes",
            control="create passed",
            failure="old UID refused",
            restored="new owner unchanged",
            teardown="stopped all workers",
            command="make test",
            predicted_utc="2020-01-01T00:00:01Z",
            observed_utc="2020-01-01T00:00:02Z",
            redacted=True,
            teardown_verified=True,
            artifacts={"raw.log": hashlib.sha256(log.read_bytes()).hexdigest()},
        )
        path.write_text(json.dumps(record))
        self.assertTrue(verify(self.root, "T", rules))
        for k, v in dict(
            scope="physical-gpu",
            issue="X",
            failure="TODO",
            artifacts={},
            redacted=False,
            observed_utc=record["predicted_utc"],
        ).items():
            path.write_text(json.dumps(dict(record, **{k: v})))
            with self.subTest(k=k), self.assertRaises(ValueError):
                verify(self.root, "T", rules)
        path.write_text(json.dumps(record))
        log.write_text("tampered")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            verify(self.root, "T", rules)


if __name__ == "__main__":
    unittest.main()
