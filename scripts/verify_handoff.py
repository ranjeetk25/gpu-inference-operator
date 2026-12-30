"""Separate the upstream experiment from the local issue tracker. No network I/O."""

import json
import re
from pathlib import Path

from budget import require

TARGETS = {
    "kubernetes-sigs/kueue",
    "kubernetes-sigs/gateway-api-inference-extension",
    "llm-d/llm-d-router",
    "NVIDIA/gpu-operator",
    "NVIDIA/k8s-dra-driver-gpu",
    "vllm-project/vllm",
}


def verify(root: Path, key: str, record: dict):
    ref = record["upstream"]
    require(ref["repository"] in TARGETS, "unrecognized contribution target")
    base, head = ref["base"], ref["head"]
    require(
        all(re.fullmatch("[0-9a-f]{40}", sha) and sha != "0" * 40 for sha in (base, head)),
        "use full upstream commit IDs",
    )
    require(len({base, head, record["commit"]}) == 3, "separate the tracker, base and patch")
    if key == "W19-C":
        prefix = f"https://github.com/{ref['repository']}/pull/"
        require(record["url"].startswith(prefix), "PR belongs to another repository")
    prefix = f"evidence/redacted/{key}/"
    diff = prefix + "change.diff"
    log = prefix + "runs.json"
    require({diff, log} <= record["artifacts"].keys(), "hash the upstream diff and transcript")
    patch = (root / diff).read_text()
    require(
        patch.startswith("diff --git ")
        and "\n@@ " in patch
        and re.search(r"^[+-](?![+-]{2} )\S?.+", patch, re.M),
        "expected a focused text patch",
    )
    runs = json.loads((root / log).read_text())
    require(isinstance(runs, list), "expected an array of independent upstream runs")
    required = {"baseline": (base, True), "red": (None, False), "control": (None, True)}
    if key.startswith("W19"):
        required.update(green=(head, True), reverted=(None, False))
    else:
        required["red"] = (head, False)
    seen = set()
    for run in runs:
        stage = run["stage"]
        if stage not in required:
            continue
        expected_commit, success = required[stage]
        require(
            isinstance(run["revision"], str)
            and re.fullmatch("[0-9a-f]{40}", run["revision"])
            and run["revision"] not in {"0" * 40, record["commit"]}
            and (not expected_commit or run["revision"] == expected_commit),
            f"invalid {stage} revision",
        )
        require(
            type(run["exit_code"]) is int
            and 0 <= run["exit_code"] <= 255
            and (run["exit_code"] == 0) == success,
            f"unexpected {stage} exit",
        )
        for field in ("command", "output"):
            require(
                isinstance(run[field], str) and len(run[field].strip()) >= 6,
                f"missing {stage} {field}",
            )
        seen.add(stage)
    require(seen == required.keys(), "incomplete upstream transcript")
    require(
        len({run["output"].strip() for run in runs if run["stage"] in required}) >= 2,
        "identical upstream output",
    )
    return True
