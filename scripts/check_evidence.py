#!/usr/bin/env python3
"""Check a review packet offline. No publishing or approval capability."""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import PurePosixPath

from budget import CAPS, MONTHLY, ROOT, money, require, stamp


def regular(root, relative):
    require(isinstance(relative, str) and relative, "use a relative path")
    path = PurePosixPath(relative)
    require(
        not path.is_absolute() and ".." not in path.parts and str(path) == relative, "unsafe path"
    )
    require(
        path.parts and path.parts[0] not in {".git", ".github", "bin", ".venv", ".cache"},
        "reserved path",
    )
    result = root.joinpath(*path.parts)
    require(
        result.resolve() == result and result.is_file() and result.stat().st_size > 0,
        "missing, empty, or symlinked file " + str(relative),
    )
    return result


def meaningful(text, minimum=8):
    require(
        isinstance(text, str)
        and len(text.strip()) >= minimum
        and not re.search(
            r"\b(todo|tbd|unknown|placeholder|example|pending|unverified|n/a)\b|[<>{}]", text, re.I
        ),
        "supply a concrete description",
    )


def check_gpu(record, week):
    hw = record["hardware"]
    for name in ("sku", "driver", "cuda", "engine", "allocation"):
        meaningful(hw[name], 3)
        require(
            not re.search(r"mock|synthetic|simulat|virtual device|fixture|^cpu", hw[name], re.I),
            "no mock hardware",
        )
    n = hw["gpu_count"]
    require(type(n) is int, "GPU count must be an integer")
    if week in {"W15", "W16"}:
        require(n in (2, 4), "use a two or four GPU host")
    elif week in {"W02", "W03", "W04"}:
        require(
            n == 1
            and re.search(r"\b[AH]100\b", hw["sku"], re.I)
            and re.search(r"80\s*G", hw["sku"], re.I),
            "80 GB A100 or H100 required",
        )
    else:
        require(n in (1, 2), "one or two physical GPUs required")
    if week not in {"W15", "W16"}:
        require(
            hw["model_revision"] == "b968826d9c46dd6066d109eabc6255188de91218"
            and hw["precision"] == "BF16",
            "primary lane requires pinned 8B BF16",
        )
    spend = record["spend"]
    minutes, rate, cap = CAPS[week]
    elapsed = spend["week_billed_minutes"]
    require(type(elapsed) is int and 0 < elapsed <= minutes, "week time exceeded")
    actual = money(spend["week_usd"])
    highest = money(spend["peak_host_usd_per_hour"])
    require(0 < highest <= rate and 0 < actual <= cap, "cost ceiling exceeded")
    require(actual <= money(spend["month_usd"]) <= MONTHLY, "monthly cost inconsistent")
    require(
        spend["resources_remaining"] == 0 and type(spend["resources_remaining"]) is int,
        "paid resources remain",
    )
    require(spend["provider_termination_verified"] is True, "verify terminal state")


def verify(root, key, rules):
    require(key in rules, "unknown issue")
    rule = rules[key]
    packet = f"evidence/{key}.json"
    record = json.loads(regular(root, packet).read_text())
    require(record["issue"] == key and record["scope"] == rule["scope"], "wrong record or scope")
    require(record["type"] == rule["type"], "wrong evidence type")
    commit = record["commit"]
    require(re.fullmatch("[0-9a-f]{40}", commit) is not None, "expected a full Git commit")
    subprocess.run(
        ["git", "merge-base", "--is-ancestor", commit, "HEAD"],
        cwd=root,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    require(
        stamp(record["predicted_utc"])
        < stamp(record["observed_utc"])
        <= datetime.now(timezone.utc),
        "save the prediction before observation, both UTC",
    )
    for field in ("prediction", "control", "failure", "restored", "teardown", "command"):
        meaningful(record[field])
    require(
        len({record[k].strip() for k in ("control", "failure", "restored")}) == 3,
        "separate control, fault and recovery",
    )
    require(
        record["redacted"] is True and record["teardown_verified"] is True,
        "verify redaction and cleanup",
    )
    artifacts = record["artifacts"]
    require(
        isinstance(artifacts, dict) and artifacts and packet not in artifacts, "attach raw evidence"
    )
    require(set(rule["required"]).issubset(artifacts), "missing issue-specific output")
    for rel, digest in artifacts.items():
        f = regular(root, rel)
        with f.open("rb") as src:
            require(
                hashlib.file_digest(src, "sha256").hexdigest() == digest, "hash mismatch " + rel
            )
        if f.suffix == ".json":
            body = json.loads(f.read_text())
            require(isinstance(body, (list, dict)) and body, "empty JSON evidence")
    if rule["type"] == "ADR/Writeup":
        require(
            any(rel.endswith(".md") and rel.startswith("docs/") for rel in artifacts),
            "attach a decision record",
        )
    if rule["type"] == "Benchmark-JSON" or rule["scope"] == "physical-gpu":
        trace = record["observations"]
        require(trace in artifacts and trace.endswith(".json"), "attach a JSON sample index")
        rows = json.loads(regular(root, trace).read_text())
        require(isinstance(rows, list) and len(rows) >= 2, "include observations for both arms")
        for row in rows:
            meaningful(row["arm"], 2)
            meaningful(row["metric"], 2)
            meaningful(row["unit"], 1)
            require(
                type(row["value"]) in (int, float) and math.isfinite(row["value"]),
                "invalid observation",
            )
            require(row["raw"] != trace and row["raw"] in artifacts, "missing raw source")
        require(len({row["arm"] for row in rows}) >= 2, "missing comparison")
    if rule["scope"] == "physical-gpu":
        check_gpu(record, key[:3])
        from verify_operator import verify as verify_physical

        verify_physical(root, key, record)
    if rule.get("handoff"):
        from verify_handoff import verify as verify_handoff

        verify_handoff(root, key, record)
    if rule["type"] == "Upstream-PR":
        require(
            re.fullmatch(
                r"https://github\.com/(?:kubernetes-sigs/(?:kueue|gateway-api-inference-extension)|llm-d/llm-d-router|NVIDIA/(?:gpu-operator|k8s-dra-driver-gpu)|vllm-project/vllm)/pull/[1-9][0-9]*",
                record["url"],
            ),
            "attach an upstream PR URL",
        )
        require(record["state"] in {"draft", "open", "merged", "closed"}, "no PR state")
        if record["state"] == "merged":
            require(
                re.fullmatch("[0-9a-f]{40}", record["merge_commit"]), "missing upstream merge SHA"
            )
    return True


def main():
    rules = json.loads((ROOT / "evidence/contract.json").read_text())
    require(len(sys.argv) == 2, "supply one issue key")
    verify(ROOT, sys.argv[1], rules)
    print(
        "Offline packet checks passed. A reviewer must still verify the measurements and external claims."
    )


if __name__ == "__main__":
    try:
        main()
    except (
        ArithmeticError,
        ImportError,
        IndexError,
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        sys.exit(f"Evidence check failed. {exc}")
