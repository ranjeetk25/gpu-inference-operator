"""Synthetic transcript cases, isolated from real Git checkouts."""

import json
import tempfile
import unittest
from pathlib import Path

from verify_handoff import verify


class HandoffTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.token = "W19-C"
        self.folder = self.root / "evidence/redacted" / self.token
        self.folder.mkdir(parents=True)
        self.diff = self.folder / "change.diff"
        self.diff.write_text("diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1 +1 @@\n-a\n+b\n")
        self.log = self.folder / "runs.json"
        self.runs = [
            dict(
                stage=stage,
                revision=rev * 40,
                command="go test",
                exit_code=code,
                output=f"test fixture {stage}",
            )
            for stage, rev, code in [
                ("baseline", "a", 0),
                ("red", "c", 1),
                ("control", "c", 0),
                ("green", "b", 0),
                ("reverted", "c", 1),
            ]
        ]
        self.log.write_text(json.dumps(self.runs))
        self.packet = dict(
            commit="d" * 40,
            upstream=dict(repository="kubernetes-sigs/kueue", base="a" * 40, head="b" * 40),
            artifacts={str(p.relative_to(self.root)): "fixture" for p in (self.diff, self.log)},
            url="https://github.com/kubernetes-sigs/kueue/pull/1",
        )

    def test_independent_revisions(self):
        self.assertTrue(verify(self.root, self.token, self.packet))
        for bad in ("a" * 40, "d" * 40, "invalid"):
            ref = dict(self.packet["upstream"], head=bad)
            with self.assertRaises(ValueError):
                verify(self.root, self.token, dict(self.packet, upstream=ref))
        with self.assertRaisesRegex(ValueError, "another repository"):
            verify(
                self.root,
                self.token,
                dict(self.packet, url="https://github.com/other/project/pull/1"),
            )

    def test_missing_or_false_red(self):
        for rows in (self.runs[1:], [dict(row, exit_code=0) for row in self.runs]):
            self.log.write_text(json.dumps(rows))
            with self.assertRaises(ValueError):
                verify(self.root, self.token, self.packet)

    def test_no_patch(self):
        self.diff.write_text("nothing changed")
        with self.assertRaisesRegex(ValueError, "text patch"):
            verify(self.root, self.token, self.packet)

    def test_reproducer(self):
        self.folder.rename(self.folder.parent / "W18-B")
        self.packet["upstream"]["head"] = "c" * 40
        self.packet["artifacts"] = {
            k.replace(self.token, "W18-B"): v for k, v in self.packet["artifacts"].items()
        }
        self.assertTrue(verify(self.root, "W18-B", self.packet))


if __name__ == "__main__":
    unittest.main()
