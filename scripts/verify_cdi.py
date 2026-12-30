"""Check two redacted W10 container observations offline, ready for W12 replay."""

import argparse
import json
import re
from pathlib import Path

from budget import require, stamp

MATCH = {"runtime", "handler", "injection", "spec", "node", "image_sha256", "probe"}
FIELDS = MATCH | {
    "kind",
    "utc",
    "allocated",
    "resolved",
    "device_nodes",
    "mounts",
    "access",
    "probe_result",
}
DEVICE = r"nvidia\.com/gpu=(?:gpu-|mig-)?[0-9]{1,3}"
NODE = r"/dev/nvidia(?:[0-9]{1,3}|ctl|-uvm(?:-tools)?|-modeset|-caps/nvidia-cap[0-9]{1,4})"
MOUNT = r"(?:(?:libcuda|libnvidia-ml)\.so(?:\.[0-9]{1,4})*|nvidia-smi|gpu-mount-[0-9]{1,3})"
DIRECTORY = r"(?:/etc/cdi|/run/cdi|/var/run/cdi|dir-[0-9]{1,3})"


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate CDI JSON key")
    return result


def matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value)


def names(values, pattern, field):
    require(
        isinstance(values, list)
        and all(matches(item, pattern) for item in values)
        and len(set(values)) == len(values),
        f"CDI {field} requires distinct normalized names",
    )
    return set(values)


def snapshot(path, positive):
    body = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    role = "allocated_cdi" if positive else "unallocated_cdi"
    require(isinstance(body, dict) and body.keys() == FIELDS, f"invalid CDI fields in {role}")
    require(body["kind"] == role, "swapped CDI roles")
    require(
        body["runtime"] == "containerd"
        and matches(body["handler"], r"(?:runc|nvidia|nvidia-cdi|handler-[0-9]{1,3})")
        and matches(body["node"], r"node-[0-9]{1,3}")
        and matches(body["image_sha256"], r"[0-9a-f]{64}"),
        "invalid CDI runtime, handler, node alias or image digest",
    )
    require(
        matches(
            body["utc"],
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)",
        ),
        "expected a CDI UTC timestamp",
    )
    captured = stamp(body["utc"])
    allocated = names(body["allocated"], DEVICE, "allocated")
    resolved = names(body["resolved"], DEVICE, "resolved")
    nodes = names(body["device_nodes"], NODE, "device_nodes")
    mounts = names(body["mounts"], MOUNT, "mounts")

    spec = body["spec"]
    require(
        isinstance(spec, dict) and spec.keys() == {"dirs", "source", "listed"},
        "invalid CDI spec evidence",
    )
    dirs = names(spec["dirs"], DIRECTORY, "spec.dirs")
    if body["injection"] == "persistent-cdi":
        listed = names(spec["listed"], DEVICE, "spec.listed")
        require(
            dirs and spec["source"] == "nvidia-ctk-cdi-list" and listed and allocated <= listed,
            "persistent CDI requires a matching host inventory",
        )
    else:
        require(
            body["injection"] == "jit-cdi"
            and spec["source"] in ("nri-edits", "runtime-edits")
            and spec["listed"] is None,
            "expected proven just-in-time CDI edits",
        )
    require(body["probe"] in ("torch-cuda-tensor", "cuda-memset"), "invalid CDI operation")
    if positive:
        require(
            allocated
            and allocated == resolved
            and mounts
            and any(re.fullmatch(r"/dev/nvidia[0-9]+", item) for item in nodes)
            and body["access"] is True
            and body["probe_result"] == "success",
            "CDI allocation, resolution, device, mount or access mismatch",
        )
    else:
        require(
            not (allocated or resolved or nodes or mounts)
            and body["access"] is False
            and body["probe_result"] in ("no-device", "access-denied"),
            "CDI negative control shows GPU edits, access or an inconclusive probe",
        )
    return body, captured


def verify_pair(allocated_path, unallocated_path):
    granted, t1 = snapshot(allocated_path, True)
    denied, t2 = snapshot(unallocated_path, False)
    for field in sorted(MATCH):
        require(granted[field] == denied[field], f"unmatched CDI {field}")
    return min(t1, t2), max(t1, t2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("allocated", type=Path)
    parser.add_argument("unallocated", type=Path)
    args = parser.parse_args()
    try:
        verify_pair(args.allocated, args.unallocated)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print("Matched W10 snapshots. Now verify both classifications with the diagnostics CLI.")
