#!/usr/bin/env python3
"""Synthetic windows and disposable loopback tests. Never submit these as lab data."""

import asyncio
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import traffic as t


def fixture(path, week, arm, pattern, start_utc, seed=17, count=8, rate=4):
    """Create a tiny, deterministic test packet for offline integration tests only."""
    if start_utc.utcoffset() is None:
        raise ValueError("use a timezone-aware timestamp")
    start_utc = start_utc.astimezone(timezone.utc)
    cfg = t.config(week, arm, pattern, count, rate, seed)
    rows = [cfg]
    for entry in t.plan(cfg):
        phase, index, due, _ = entry
        if phase == "steady" and index == 0:
            rows.append(dict(kind="window", start_utc=start_utc.isoformat()))
        # First token after 100ms. 63 remaining tokens at 2ms each.
        chunks = [[due + (100 + 2 * i) * 1_000_000, 1] for i in range(t.DECODE)]
        rows.append(
            dict(
                t.identity(cfg, entry),
                chunks=chunks,
                dispatch_ns=due,
                end_ns=chunks[-1][0] + 1000,
                error=None,
            )
        )
    rows.append(t.stop_row(start_utc, t.horizon(cfg)))
    with Path(path).open("x", encoding="ascii") as out:
        for row in rows:
            print(t.encode(row), file=out)
    return t.replay(path, week, arm, pattern)


def event(choice=None, usage=None):
    body = dict(model=t.MODEL, choices=[choice] if choice else [], usage=usage)
    return b"data: " + t.encode(body).encode() + b"\n\n"


def chunks(prompt):
    ids = t.expected_ids(prompt)
    first = event(dict(index=0, prompt_token_ids=ids, token_ids=[5], finish_reason=None))
    last = event(dict(index=0, token_ids=[9] * 63, finish_reason="length"))
    usage = event(
        usage=dict(prompt_tokens=len(ids), completion_tokens=64, total_tokens=len(ids) + 64)
    )
    return first, last + usage + b"data: [DONE]\n\n"


class TrafficTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.start = datetime(2027, 3, 13, 6, tzinfo=timezone.utc)

    def test_pairs(self):
        for week, patterns in (("W10", ("unique",)), ("W17", ("shared", "unique"))):
            traces = set()
            for pattern in patterns:
                pair = []
                for arm in t.ARMS[week]:
                    path = self.folder / f"{arm}-{pattern}.jsonl"
                    stats = fixture(path, week, arm, pattern, self.start)
                    self.assertEqual(stats["scheduled"], 8)
                    self.assertEqual(stats["completed"], 8)
                    self.assertEqual(stats["ttft_p95_ms"], 100)
                    self.assertEqual(stats["tpot_p99_ms"], 2)
                    self.assertEqual(stats["goodput_rps"], 4)
                    self.assertEqual(
                        stats["end_utc"], (self.start + timedelta(seconds=2)).isoformat()
                    )
                    pair.append(stats["trace_sha256"])
                    with self.assertRaises(ValueError):
                        t.replay(path, week, "wrong", pattern)
                self.assertEqual(*pair)
                traces.add(pair[0])
            self.assertEqual(len(traces), len(patterns))

    def test_aware_fixture(self):
        args = self.folder / "timezone.jsonl", "W10", "cpu", "unique"
        with self.assertRaises(ValueError):
            fixture(*args, self.start.replace(tzinfo=None))
        local = self.start.astimezone(timezone(timedelta(hours=5, minutes=30)))
        stats = fixture(*args, local)
        self.assertEqual(stats["start_utc"], self.start.isoformat())
        self.assertEqual(stats["max_dispatch_lag_ms"], 0)

    def test_early_timer_wakeup(self):
        async def check():
            with (
                patch.object(t.time, "monotonic_ns", side_effect=[100, 199, 200]),
                patch.object(t.asyncio, "sleep") as sleep,
            ):
                await t.wait_until(200)
                self.assertEqual(
                    [call.args for call in sleep.await_args_list], [(100 / t.NS,), (1 / t.NS,)]
                )

        asyncio.run(check())

    def test_shape(self):
        for week, arm, pattern, n in (
            ("W10", "cpu", "unique", 512),
            ("W17", "load", "unique", 1152),
            ("W17", "prefix", "shared", 1152),
        ):
            cfg = t.config(week, arm, pattern, 8)
            entries = list(t.plan(cfg))
            self.assertEqual(len({x[3] for x in entries}), len(entries))
            self.assertTrue(all(len(t.expected_ids(x[3])) == n for x in entries))
            if week == "W17":
                self.assertEqual(entries[2][3][:2048] == entries[3][3][:2048], pattern == "shared")
                self.assertNotEqual(entries[1][3][:2048], entries[3][3][:2048])
        self.assertEqual(t.expected_ids(" A B Z"), [362, 425, 1863])
        self.assertRaises(ValueError, t.config, "W10", "cpu", "shared")
        self.assertRaises(ValueError, t.config, "W17", "cpu", "unique")
        self.assertRaises(ValueError, t.config, "W17", "load", "unique", 10, float("nan"))

    def test_incomplete_and_tampered(self):
        path = self.folder / "one.jsonl"
        args = (path, "W17", "load", "shared")
        fixture(*args, self.start)
        lines = path.read_text().splitlines()
        for n, field, value in (
            (6, "index", 0),
            (5, "chunks", []),
            (5, "chunks", [[2, 80]]),
            (5, "chunks", [[-1, 1]]),
            (5, "prompt_sha256", "bogus"),
            (5, "due_ns", -1),
            (5, "end_ns", 0),
            (1, "error", "transport"),
            (5, "error", "http_200"),
            (5, "error", "http_503"),
            (5, "error", "client_busy"),
            (5, "error", "client_late"),
            (5, "index", False),
            (5, "due_ns", 0.0),
            (-1, "elapsed_ns", 1),
            (-1, "end_utc", self.start.isoformat()),
        ):
            with self.subTest(field=field):
                changed = lines.copy()
                changed[n] = t.encode({**json.loads(lines[n]), field: value})
                path.write_text("\n".join(changed))
                with self.assertRaises(ValueError):
                    t.replay(*args)
        for keep in (lines[:-1], lines[1:], lines[:6] + lines[7:]):
            path.write_text("\n".join(keep))
            with self.assertRaises(ValueError):
                t.replay(*args)

    def test_failure_and_late_slo(self):
        path = self.folder / "arm.jsonl"
        args = (path, "W10", "cpu", "unique")
        fixture(*args, self.start)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        rows[5].update(error="http_503", chunks=[])
        rows[6].update(chunks=[[650_000_000, 1], [800_000_000, 63]], end_ns=800_001_000)
        path.write_text("\n".join(map(t.encode, rows)))
        stats = t.replay(*args)
        self.assertEqual((stats["scheduled"], stats["completed"], stats["slo_met"]), (8, 7, 6))
        self.assertEqual(stats["ttft_p95_ms"], 525)
        self.assertEqual(stats["goodput_rps"], 3)
        for row in rows[5:-1]:
            row.update(error="transport")
        path.write_text("\n".join(map(t.encode, rows)))
        with self.assertRaisesRegex(ValueError, "zero completed"):
            t.replay(*args)

    def test_stream_requires_token_ids_counts_and_done(self):
        prompt = " A B"
        valid = dict(index=0, prompt_token_ids=[362, 425], token_ids=[2])
        for update in (
            dict(prompt_token_ids=[]),
            dict(token_ids=None),
            dict(token_ids=[-1]),
            dict(index=2),
            dict(token_ids=[5] * 65),
            dict(finish_reason="stop"),
        ):
            with self.subTest(update=update), self.assertRaises(ValueError):
                t.Stream(prompt).feed(event({**valid, **update})[6:], 1)
        state = t.Stream(prompt)
        state.feed(event(valid)[6:], 1)
        with self.assertRaises(ValueError):
            state.feed(b"[DONE]", 2)

    def test_budget(self):
        cfg = t.config("W10", "cpu", "unique")
        with patch.dict(os.environ, {}, clear=True):
            for week, seconds in (("W10", 0), ("W10", 40), ("W17", 1000)):
                os.environ.update(
                    GPU_BUDGET_WEEK=week,
                    GPU_BUDGET_END_UTC=(
                        datetime.now(timezone.utc) + timedelta(seconds=seconds)
                    ).isoformat(),
                )
                with self.assertRaises(ValueError):
                    t.deadline("W10", cfg)
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            asyncio.run(t.capture(self.folder / "window.jsonl", cfg, 8000))
        self.assertFalse((self.folder / "window.jsonl").exists())

    def test_loopback(self):
        asyncio.run(self.loopback())

    async def loopback(self):
        received, errors = [], []
        first_steady_open = asyncio.Event()
        second_steady_sent = asyncio.Event()

        async def handle(reader, writer):
            try:
                header = await reader.readuntil(b"\r\n\r\n")
                self.assertTrue(header.startswith(b"POST /v1/completions HTTP/1.1\r\n"))
                self.assertIn(b"X-Request-Id: ", header)
                length = int(header.split(b"Content-Length: ")[1].split(b"\r")[0])
                req = json.loads(await reader.readexactly(length))
                self.assertEqual(req, t.payload(req["prompt"]))
                received.append(req["prompt"])
                i = len(received)
                if i == 4:
                    first_steady_open.set()
                    await asyncio.wait_for(second_steady_sent.wait(), timeout=1.5)
                if i == 5:
                    self.assertTrue(first_steady_open.is_set())
                    second_steady_sent.set()
                    writer.write(b"HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\n\r\n")
                    return
                first, last = chunks(req["prompt"])
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream; charset=utf-8\r\n"
                )
                if i % 2:
                    writer.write(b"Transfer-Encoding: chunked\r\n\r\n")
                    for block in (first[:3], first[3:], last):
                        writer.write(f"{len(block):x}\r\n".encode() + block + b"\r\n")
                        await writer.drain()
                        await asyncio.sleep(0.005)
                    writer.write(b"0\r\n\r\n")
                else:
                    writer.write(
                        f"Content-Length: {len(first) + len(last)}\r\n\r\n".encode() + first
                    )
                    await writer.drain()
                    await asyncio.sleep(0.01)
                    writer.write(last)
            except Exception as exc:
                errors.append(exc)
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        cfg = t.config("W17", "prefix", "shared", count=3, rate=8)
        path = self.folder / "loopback.jsonl"
        stop = datetime.now(timezone.utc) + timedelta(minutes=2)
        async with server:
            with patch.dict(os.environ, GPU_BUDGET_WEEK="W17", GPU_BUDGET_END_UTC=stop.isoformat()):
                await t.capture(path, cfg, port)
                with self.assertRaises(FileExistsError):
                    await t.capture(path, cfg, port)
        self.assertFalse(errors)
        self.assertEqual(received, [entry[3] for entry in t.plan(cfg)])
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.assertNotIn(received[0], path.read_text())
        stats = t.replay(path, "W17", "prefix", "shared")
        self.assertEqual(
            (stats["scheduled"], stats["completed"], stats["errors"]), (3, 2, {"http_503": 1})
        )


if __name__ == "__main__":
    unittest.main()
