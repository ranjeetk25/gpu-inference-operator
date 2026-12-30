#!/usr/bin/env python3
"""Loopback-only vLLM client for paired W10 and W17 lab windows."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import random
import re
import string
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from budget import require, stamp

MODEL = "Qwen/Qwen3-8B"
REVISION = "b968826d9c46dd6066d109eabc6255188de91218"
# Qwen3-8B tokenizer.json, space-prefixed ASCII capitals A through Z.
LETTER_IDS = (
    362,
    425,
    356,
    422,
    468,
    434,
    479,
    472,
    358,
    619,
    730,
    444,
    386,
    451,
    506,
    393,
    1207,
    431,
    328,
    350,
    547,
    647,
    467,
    1599,
    809,
    1863,
)
ARMS = {"W10": ("cpu", "queue"), "W17": ("load", "prefix")}
PREP = ("cold", "warmup", "prime")
DECODE = 64
NS = 10**9
TIMEOUT = 15
MAX_LIVE = 64
MAX_LAG_NS = 100_000_000
MAX_BYTES = 1 << 20
ERRORS = {"timeout", "transport", "invalid_stream", "client_busy", "client_late"}
TTFT_LIMIT_MS = 500
TPOT_LIMIT_MS = 50


def encode(item):
    return json.dumps(item, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(text):
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def config(week, arm, pattern, count=120, rate=4, seed=17):
    require(week in ARMS and arm in ARMS[week], "invalid arm")
    require(pattern == "unique" or week == "W17" and pattern == "shared", "invalid pattern")
    require(type(count) is int and 1 <= count <= 1200, "count must be 1..1200")
    require(
        type(rate) in (int, float) and 0.5 <= rate <= 64 and count / rate <= 300,
        "require 0.5..64 arrivals/s and at most 300s",
    )
    require(type(seed) is int and 0 <= seed < 2**32, "invalid seed")
    return dict(
        kind="traffic-v1",
        model=MODEL,
        revision=REVISION,
        week=week,
        arm=arm,
        pattern=pattern,
        count=count,
        rate=float(rate),
        seed=seed,
        decode=DECODE,
    )


def letters(key, count):
    rng = random.Random(key)
    return "".join(rng.choice(string.ascii_uppercase) for _ in range(count))


def sample(cfg, phase, index):
    # Send text to the Gateway so the prefix scorer sees the actual workload.
    key = f"{cfg['seed']}/{phase}/{index}"
    if cfg["week"] == "W10":
        chars = letters(key, 512)
    else:
        shared = cfg["pattern"] == "shared" and phase in ("prime", "steady")
        stem = f"{cfg['seed']}/common" if shared else key
        chars = letters("prefix/" + stem, 1024) + letters("tail/" + key, 128)
    return "".join(" " + c for c in chars)


def expected_ids(prompt):
    return [LETTER_IDS[ord(c) - 65] for c in prompt[1::2]]


def plan(cfg):
    for phase in PREP:
        yield phase, 0, 0, sample(cfg, phase, 0)
    # W10 bursts at 2x for the first quarter of requests, then holds the
    # configured rate. The same fixed observation window includes the drain.
    burst = cfg["count"] // 4 if cfg["week"] == "W10" else 0
    for i in range(cfg["count"]):
        due = round(NS * (i - min(i, burst) / 2) / cfg["rate"])
        yield "steady", i, due, sample(cfg, "steady", i)


def identity(cfg, entry):
    phase, index, due, prompt = entry
    h = digest(prompt)
    rid = digest(f"{cfg['week']}/{cfg['arm']}/{cfg['pattern']}/{phase}/{index}/{h}")[:24]
    return dict(
        kind="request", phase=phase, index=index, due_ns=due, prompt_sha256=h, request_id=rid
    )


def payload(prompt):
    return dict(
        model=MODEL,
        prompt=prompt,
        max_tokens=DECODE,
        stream=True,
        stream_options={"include_usage": True},
        return_token_ids=True,
        ignore_eos=True,
        add_special_tokens=False,
        temperature=0,
        n=1,
    )


@dataclass
class Stream:
    prompt: str
    chunks: list = field(default_factory=list)
    saw_prompt: bool = False
    finish: bool = False
    usage: bool = False
    done: bool = False
    tokens: int = 0

    def feed(self, data, at_ns):
        require(not self.done, "extra SSE data")
        if data == b"[DONE]":
            require(self.finish and self.usage and self.tokens == DECODE, "incomplete stream")
            self.done = True
            return
        event = json.loads(data)
        require(
            isinstance(event, dict) and "error" not in event and event.get("model") == MODEL,
            "unexpected response",
        )
        choices = event.get("choices")
        if choices == []:
            usage = event.get("usage")
            require(
                self.finish
                and not self.usage
                and isinstance(usage, dict)
                and usage.get("prompt_tokens") == len(self.prompt) // 2
                and usage.get("completion_tokens") == DECODE
                and usage.get("total_tokens") == len(self.prompt) // 2 + DECODE,
                "wrong usage",
            )
            self.usage = True
            return
        require(
            isinstance(choices, list) and len(choices) == 1 and not self.finish,
            "unexpected choices",
        )
        choice = choices[0]
        require(isinstance(choice, dict) and choice.get("index") == 0, "wrong choice")
        ids = choice.get("prompt_token_ids")
        if not self.saw_prompt:
            require(ids == expected_ids(self.prompt), "wrong tokenizer or prompt")
            self.saw_prompt = True
        else:
            require(ids is None, "repeated prompt")
        ids = choice.get("token_ids")
        require(
            isinstance(ids, list) and all(type(i) is int and 0 <= i < 151936 for i in ids),
            "bad delta",
        )
        if ids:
            self.tokens += len(ids)
            require(self.tokens <= DECODE, "too many tokens")
            self.chunks.append([at_ns, len(ids)])
        reason = choice.get("finish_reason")
        if reason is not None:
            require(reason == "length" and self.tokens == DECODE, "incomplete decode")
            self.finish = True


class HTTPStatus(Exception):
    pass


async def response_body(reader):
    header = await reader.readuntil(b"\r\n\r\n")
    lines = header[:-4].split(b"\r\n")
    match = re.fullmatch(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: .*)?", lines[0])
    require(match is not None, "bad status line")
    status = int(match.group(1))
    if status != 200:
        raise HTTPStatus(status)
    headers = {}
    for line in lines[1:]:
        key, value = line.split(b":", 1)
        key = key.lower()
        if key in {b"transfer-encoding", b"content-length", b"content-type"}:
            require(key not in headers, "duplicate framing header")
            headers[key] = value.strip().lower()
    require(
        headers.get(b"content-type", b"").split(b";")[0].strip() == b"text/event-stream",
        "expected SSE",
    )
    require(
        headers.get(b"transfer-encoding", b"chunked") == b"chunked", "unsupported transfer encoding"
    )
    total = 0
    if b"transfer-encoding" in headers:
        require(b"content-length" not in headers, "ambiguous framing")
        while True:
            line = await reader.readuntil(b"\r\n")
            n = int(line.split(b";")[0], 16)
            require(0 <= n <= MAX_BYTES - total, "invalid chunk")
            if n == 0:
                while await reader.readuntil(b"\r\n") != b"\r\n":
                    pass
                return
            total += n
            while n:
                block = await reader.read(min(n, 16384))
                require(block, "truncated chunk")
                n -= len(block)
                yield block
            require(await reader.readexactly(2) == b"\r\n", "bad chunk delimiter")
    else:
        length = headers.get(b"content-length")
        limit = int(length) if length is not None else MAX_BYTES + 1
        require(0 < limit <= MAX_BYTES + (length is None), "invalid length")
        while total < limit:
            block = await reader.read(min(limit - total, 16384))
            if not block:
                require(length is None, "truncated body")
                return
            total += len(block)
            require(total <= MAX_BYTES, "body too large")
            yield block


async def send(port, request_id, state, base):
    data = encode(payload(state.prompt)).encode("ascii")
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        header = (
            f"POST /v1/completions HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            f"X-Request-Id: {request_id}\r\nAccept: text/event-stream\r\n"
            "Content-Type: application/json\r\nConnection: close\r\n"
            f"Content-Length: {len(data)}\r\n\r\n"
        )
        writer.write(header.encode("ascii") + data)
        await writer.drain()
        buffer = b""
        fields = []
        async for block in response_body(reader):
            at = time.monotonic_ns() - base
            buffer += block
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                line = line.rstrip(b"\r")
                if line.startswith(b"data:"):
                    fields.append(line[5:].lstrip())
                elif not line and fields:
                    state.feed(b"\n".join(fields), at)
                    fields.clear()
        require(state.done and not fields and not buffer.strip(), "missing SSE terminator")
    finally:
        writer.close()


def horizon(cfg):
    return round(cfg["count"] * NS / cfg["rate"])


def deadline(week, cfg):
    require(os.environ.get("GPU_BUDGET_WEEK") == week, "launch through scripts/budget.py")
    end = stamp(os.environ.get("GPU_BUDGET_END_UTC", ""))
    remaining = (end - datetime.now(timezone.utc)).total_seconds()
    # Never borrow the budget guard's cleanup reserve for client drain.
    require(
        remaining > (len(PREP) + 1) * TIMEOUT + horizon(cfg) / NS + 3,
        "insufficient time for preparation, arrivals and drain",
    )
    return remaining


async def request(cfg, entry, port, base, busy=False):
    row = identity(cfg, entry)
    sent = time.monotonic_ns() - base
    state = Stream(entry[3])
    error = None
    if busy:
        error = "client_busy"
    elif sent - row["due_ns"] > MAX_LAG_NS:
        error = "client_late"
    else:
        try:
            async with asyncio.timeout(TIMEOUT):
                await send(port, row["request_id"], state, base)
            if len(state.chunks) < 2 or state.chunks[0][0] == state.chunks[-1][0]:
                error = "invalid_stream"
        except HTTPStatus as exc:
            error = f"http_{exc.args[0]}"
        except TimeoutError:
            error = "timeout"
        except (OSError, asyncio.IncompleteReadError):
            error = "transport"
        except (ValueError, TypeError, RecursionError, asyncio.LimitOverrunError):
            error = "invalid_stream"
    return dict(
        row, dispatch_ns=sent, chunks=state.chunks, end_ns=time.monotonic_ns() - base, error=error
    )


def stop_row(start, elapsed):
    end = start + timedelta(microseconds=round(elapsed / 1000))
    return dict(kind="stop", elapsed_ns=elapsed, end_utc=end.isoformat())


async def wait_until(due_ns):
    # Event loops may resume just before the requested timestamp.
    while (remaining := due_ns - time.monotonic_ns()) > 0:
        await asyncio.sleep(remaining / NS)


async def capture(path, cfg, port):
    require(type(port) is int and 1 <= port <= 65535, "invalid loopback port")
    require(path.suffix == ".jsonl", "choose a fresh .jsonl file")
    schedule = list(plan(cfg))
    remaining = deadline(cfg["week"], cfg)
    async with asyncio.timeout(remaining):
        with open(
            path, "x", encoding="ascii", opener=lambda name, flags: os.open(name, flags, 0o600)
        ) as out:

            def save(row):
                print(encode(row), file=out, flush=True)

            save(cfg)
            for entry in schedule[: len(PREP)]:
                row = await request(cfg, entry, port, time.monotonic_ns())
                save(row)
                require(row["error"] is None, f"{entry[0]} failed, keep the partial file")

            start = datetime.now(timezone.utc)
            base = time.monotonic_ns()
            save(dict(kind="window", start_utc=start.isoformat()))

            async def run_one(entry):
                save(await request(cfg, entry, port, base))

            live = set()
            async with asyncio.TaskGroup() as group:
                for entry in schedule[len(PREP) :]:
                    await wait_until(base + entry[2])
                    if len(live) >= MAX_LIVE:
                        save(await request(cfg, entry, port, base, busy=True))
                    else:
                        task = group.create_task(run_one(entry))
                        live.add(task)
                        task.add_done_callback(live.discard)
                await wait_until(base + horizon(cfg))
            save(stop_row(start, time.monotonic_ns() - base))


def check_request(row, cfg, entry, limit_ns):
    expected = identity(cfg, entry)
    require(
        set(row) == set(expected) | {"dispatch_ns", "chunks", "end_ns", "error"}
        and all(type(row[k]) is type(v) and row[k] == v for k, v in expected.items()),
        "request mismatch",
    )
    sent, end, error = row["dispatch_ns"], row["end_ns"], row["error"]
    require(
        type(sent) is int and type(end) is int and expected["due_ns"] <= sent <= end <= limit_ns,
        "invalid request clock",
    )
    require(
        error is None
        or isinstance(error, str)
        and (error in ERRORS or re.fullmatch(r"http_[1-5][0-9]{2}", error)),
        "unknown error",
    )
    chunks = row["chunks"]
    require(isinstance(chunks, list) and len(chunks) <= DECODE, "invalid stream chunks")
    lag = sent - expected["due_ns"]
    if error in {"client_busy", "client_late"}:
        require(
            not chunks and (error == "client_busy" or lag > MAX_LAG_NS), "invalid client rejection"
        )
    else:
        require(lag <= MAX_LAG_NS, "request exceeds client dispatch tolerance")
    if error and error.startswith("http_"):
        require(error != "http_200" and not chunks, "invalid HTTP failure")
    previous, tokens = sent, 0
    for part in chunks:
        require(isinstance(part, list) and len(part) == 2, "bad chunk shape")
        at, size = part
        require(
            type(at) is int and previous <= at <= end and type(size) is int and size > 0,
            "bad token timing",
        )
        tokens += size
        previous = at
    require(tokens <= DECODE, "too many tokens")
    if error is not None:
        return None
    require(
        tokens == DECODE and chunks[-1][0] > chunks[0][0] and end - sent <= (TIMEOUT + 1) * NS,
        "invalid successful request",
    )
    first, last = chunks[0][0], chunks[-1][0]
    return (first - sent) / 1e6, (last - first) / 1e6 / (DECODE - 1)


def _read(path, week, arm, pattern):
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= 12 << 20,
        "require a bounded traffic file",
    )
    with path.open(encoding="ascii") as stream:
        rows = [json.loads(line) for line in stream]
    require(
        len(rows) >= len(PREP) + 4 and all(isinstance(r, dict) for r in rows), "incomplete capture"
    )
    cfg = rows[0]
    require(
        cfg == config(week, arm, pattern, cfg["count"], cfg["rate"], cfg["seed"]),
        "traffic metadata mismatch",
    )
    schedule = list(plan(cfg))
    require(len(rows) == len(schedule) + 3, "wrong request count")
    for i, entry in enumerate(schedule[: len(PREP)]):
        require(
            check_request(rows[i + 1], cfg, entry, (TIMEOUT + 2) * NS) is not None,
            "preparation failed",
        )
    window, stop = rows[len(PREP) + 1], rows[-1]
    start = stamp(window["start_utc"])
    require(window == dict(kind="window", start_utc=start.isoformat()), "wrong start marker")
    elapsed = stop["elapsed_ns"]
    require(
        type(elapsed) is int and horizon(cfg) <= elapsed <= horizon(cfg) + (TIMEOUT + 3) * NS,
        "invalid duration",
    )
    require(stop == stop_row(start, elapsed), "inconsistent end time")
    steady = sorted(rows[len(PREP) + 2 : -1], key=lambda row: row["index"])
    observations = []
    errors = {}
    # Bind the rate to the digest even for a one-request smoke run with due=0.
    schedule_hash = hashlib.sha256(
        encode([week, pattern, cfg["seed"], cfg["rate"], cfg["count"]]).encode("ascii")
    )
    for entry, row in zip(schedule[len(PREP) :], steady, strict=True):
        result = check_request(row, cfg, entry, elapsed)
        schedule_hash.update(encode([entry[1], entry[2], row["prompt_sha256"]]).encode("ascii"))
        if result is None:
            errors[row["error"]] = errors.get(row["error"], 0) + 1
        else:
            observations.append(result)
    require(observations, "zero completed requests, retain as a failed window")
    good = sum(t <= TTFT_LIMIT_MS and p <= TPOT_LIMIT_MS for t, p in observations)
    summary = dict(
        scheduled=cfg["count"],
        completed=len(observations),
        errors=errors,
        max_dispatch_lag_ms=max(r["dispatch_ns"] - r["due_ns"] for r in steady) / 1e6,
        goodput_rps=good * NS / elapsed,
        slo_met=good,
        start_utc=start.isoformat(),
        end_utc=stop["end_utc"],
        trace_sha256=schedule_hash.hexdigest(),
        elapsed_s=elapsed / NS,
        week=week,
        arm=arm,
        pattern=pattern,
        seed=cfg["seed"],
        rate=cfg["rate"],
    )
    for metric, series in zip(("ttft", "tpot"), zip(*observations), strict=True):
        values = sorted(series)
        for percentile in (50, 95, 99):
            summary[f"{metric}_p{percentile}_ms"] = values[
                math.ceil(len(values) * percentile / 100) - 1
            ]
    return summary


def replay(path, week, arm, pattern):
    """Validate raw trial structure and recompute all measured-phase statistics."""
    try:
        return _read(Path(path), week, arm, pattern)
    except (
        OSError,
        AttributeError,
        KeyError,
        IndexError,
        TypeError,
        OverflowError,
        RecursionError,
    ) as exc:
        raise ValueError("invalid traffic capture") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("week", choices=ARMS)
    parser.add_argument("arm")
    parser.add_argument("pattern", choices=("shared", "unique"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--count", type=int, default=120)
    parser.add_argument("--rate", type=float, default=4)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--replay", action="store_true", help="read an existing file offline")
    args = parser.parse_args()
    if not args.replay:
        cfg = config(args.week, args.arm, args.pattern, args.count, args.rate, args.seed)
        asyncio.run(capture(args.output, cfg, args.port))
    summary = replay(args.output, args.week, args.arm, args.pattern)
    print(encode(summary))
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as exc:
        sys.exit(f"Traffic run stopped. {exc}")
