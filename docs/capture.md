# Review a physical run

A local test exercises parsing and replay. A real result needs actual receipts, time-aligned captures, independent confirmation of the workload and a reader who can inspect the evidence. Do not attach a provider credential, IP, unredacted Pod name, UUID, prompt from a user or invoice.

## Collect

Keep the [lease](../evidence/README.md) and original files outside the checkout. Operate a single isolated lease, including the sampler, [traffic client](traffic.md), independent expiry, export and teardown. Run the sampler through `scripts/run.sh` before priming and keep it alive past drain. Start client windows only when the endpoints and telemetry are valid. Record fault attempts separately and keep their errors. Remove chargeable resources before running final checks.

One scrape target per vLLM worker must supply `pod`, `namespace=lab` and `pool=dense`. CPU seconds must have the same Pod identity. Use a dedicated DCGM job with one physical series per GPU, labeled `UUID`. Probe freshness at the actual refresh frequency. The sampler pseudonymizes these labels with a random salt for each process. IDs cannot be joined across different processes. Record restarts and target mapping privately. Cross-check hashed series against actual endpoints before export. Never infer per-tenant utilization from a physical gauge. If a backend cannot expose a required signal the comparison remains incomplete.

| Week | Trial 1 | Trial 2 | Constant conditions |
|---|---|---|---|
| W10 | cpu then queue, unique | queue then cpu, unique | One warm replica at start. Hand back ownership between arms. Same trace within each pair. |
| W17 | load then prefix for each pattern | prefix then load for each pattern | Two fixed warm workers. Use shared and unique patterns in both trials. Reset the picker and cache state between windows. |

Save one traffic JSONL file, one metrics JSONL file and one backend counts JSON document per window. A count file maps `a` and optionally `b` to successful request counts joined from sanitized backend logs. Include both worker keys during routing, even for a zero. Reconcile failed requests separately. Inspect both endpoints and the error population before interpreting skew.

## W10 only · preserve the allocation controls for W12

During the first 20 minutes of the existing W10 lease, probe two otherwise identical workload containers on the same node. Request a GPU in one and omit the request in the other. Keep the handler, image digest, security context, command and runtime configuration fixed. Use an ordinary workload image without any implicit all-GPU request. Keep private originals of the allocation decision, effective containerd configuration, resolved edits, in-container inventory and probe output. Map aliases consistently across both captures. No new rental is needed for W12.

Export two UTF-8 JSON objects, one per container. Each file is a direct input to `network/boundary.py`. Keep exactly the keys below at the top level. Use the same values for all shared fields, including the host inventory in `spec`. The unallocated container may run on a host that lists GPUs.

| Keys | Observations to normalize |
|---|---|
| `kind`, `utc` | Use `allocated_cdi` or `unallocated_cdi` and the actual probe time in UTC, such as `YYYY-MM-DDTHH:MM:SSZ`. Both must fall inside the recorded experiment. |
| `runtime`, `handler` | Confirm `containerd` and the active CRI handler. Use `runc`, `nvidia`, `nvidia-cdi` or a stable alias such as `handler-1` for a custom handler. Record the runtime version and CRI plugin configuration separately. |
| `node`, `image_sha256` | A consistent node alias such as `node-1` and the actual pulled image digest as 64 lowercase hexadecimal digits without its prefix. |
| `injection`, `spec` | Use `persistent-cdi` or `jit-cdi` with the matching evidence described below. Unknown paths leave the comparison open. |
| `allocated`, `resolved` | Separate arrays of the device plugin allocations and the names actually resolved by the runtime. Normalize UUIDs and aliases to names such as `nvidia.com/gpu=gpu-1` or `nvidia.com/gpu=mig-1`. A numeric index such as `nvidia.com/gpu=0` also works. Preserve missing or extra devices. |
| `device_nodes`, `mounts` | Arrays of GPU-specific edits observed in the realized container. Retain standard device paths such as `/dev/nvidia0`, `/dev/nvidiactl` and `/dev/nvidia-uvm`. For mounts use driver basenames such as `libcuda.so.1`, `libnvidia-ml.so.1` or `nvidia-smi`. Use `gpu-mount-1` style aliases for other GPU mount targets. |
| `probe`, `probe_result`, `access` | Run the same small GPU write and synchronize it in both containers. Use `torch-cuda-tensor` for a CUDA tensor zero-fill or `cuda-memset` for an allocation and CUDA memset. Require `success` with boolean `true` versus an observed `no-device` or `access-denied` with boolean `false`. A missing executable, timeout, unrelated error or unavailable probe is inconclusive. |

The `spec` object has exactly three fields. `dirs` is the ordered array of effective `cdi_spec_dirs`, using `/etc/cdi`, `/run/cdi`, `/var/run/cdi` or stable `dir-1` style aliases. Use `[]` only for a verified empty search path on a just-in-time setup. For persistent CDI, set `source` to `nvidia-ctk-cdi-list` and `listed` to the normalized host device names from `nvidia-ctk cdi list`. The allocated device must appear there. For just-in-time injection, use `nri-edits` or `runtime-edits` according to the observed mechanism and set `listed` to JSON `null`. Confirm this mode from the runtime trace even if no persistent file exists. Keep raw paths, UUIDs, Pod names and the alias map private.

Deduplicate each array after mapping aliases. In the allocated file the two nonempty device-name sets must match, with an indexed GPU device node and at least one GPU mount. The unallocated file needs four empty arrays for `allocated`, `resolved`, `device_nodes` and `mounts`. If either side disagrees, preserve the discrepancy and mark W10-C incomplete.

### Check the handoff before release

Run this quick offline check on your workstation during W10 readiness, before ending the lease. Start in the operator repository with both reviewed files staged locally at the paths below and the diagnostics checkout alongside it. The diagnostics CLI prints a diagnosis even for invalid inputs, so compare the exact output.

```sh
(
  set -eu
  ALLOCATED_CAPTURE=evidence/redacted/allocated_cdi.json
  UNALLOCATED_CAPTURE=evidence/redacted/unallocated_cdi.json
  BOUNDARY=../gpu-node-net-diagnostics/network/boundary.py
  python3 scripts/verify_cdi.py "$ALLOCATED_CAPTURE" "$UNALLOCATED_CAPTURE"
  test "$(python3 "$BOUNDARY" "$ALLOCATED_CAPTURE")" = allocated-access-observed
  test "$(python3 "$BOUNDARY" "$UNALLOCATED_CAPTURE")" = unallocated-control
  python3 - "$ALLOCATED_CAPTURE" "$UNALLOCATED_CAPTURE" <<'PY'
import hashlib, sys
from pathlib import Path
for name in sys.argv[1:]:
    print(hashlib.sha256(Path(name).read_bytes()).hexdigest(), name)
PY
  printf '%s\n' 'Both W12 classifications matched'
)
```

Keep this check separate from the provider cleanup command. End workloads at the guarded deadline or earlier and start provider release as the cleanup reserve begins. W10 reserves at least 25 of its 120 minutes for export and deletion. If the check fails or time runs short, save the partial evidence and release immediately. Never extend the lease to debug a capture. Confirm termination and zero remaining resources twice.

## Assemble after deletion

Follow [the common packet format](../evidence/README.md). Put reviewed captures under `evidence/redacted/`. Attach every path and SHA-256 in `artifacts`. Preserve the originals privately. Capture UTC times from synchronized clocks. The first sample precedes dispatch and the last follows drain, with at least three complete ten-second samples. For W10 the latest sample at or before the measured window must be complete with desired and available both equal to one. A window that stays at one worker can support an inconclusive result. W10 allows up to two incomplete transition samples and requires at least four complete per incomplete sample. W17 requires a stable pair throughout. No complete window can silently bridge a counter reset. Keep failures even if the packet is inconclusive.

Add `operator_windows` in time order. Use the exact arm order above, seed 17 for trial 1 and 18 for trial 2. Hold the rate and count constant across every window. Supply one object per window with `arm`, `pattern`, `repeat` (1 or 2), `traffic`, `metrics` and `backends` (paths). W17 also requires `config_sha256` of the active picker configuration and `picker_sha256` of the new picker Pod UID for each rollout. Use the same config per scorer across trials. In the common observation index set `arm` to the slash-joined values such as `cpu/unique/1`. Include these two replayed rows per window and set `raw` to its traffic path.

| Metric | Unit | Check |
|---|---|---|
| `ttft_p95_ms` | `ms` | Recomputed p95 for the window |
| `goodput_rps` | `req/s` | Recomputed qualifying rate including drain |

For each week add `control_log` and `fault_log` paths. Each points to a JSON object whose `kind` is that field name and whose `events` contains at least two distinct redacted observations as objects. Each event needs `utc` (ISO 8601 UTC), `condition` (a short description) and `values` (a nonempty object of numeric measurements with units in their names). Order them by strictly increasing time. Preserve at least two distinct conditions or measurements. Include the incidents within the same measured lease window and its export reserve limit. In W10 use the control log for desired vs available and HPA events. Use the fault log for missing scrapes, fixed fallback and recovery. In W17 include route status, endpoint count, activation, a hot-worker incident, recovery and actual prefix-hit counter deltas. Missing cache information precludes causal attribution. Keep partial results labeled separately.

In the W10-C packet also set `allocated_cdi` and `unallocated_cdi` to the two distinct snapshot paths above. Attach their printed SHA-256 values in `artifacts` alongside the existing traffic, metrics, backend counts and incident logs. The [pair verifier](../scripts/verify_cdi.py) reads each snapshot directly. Preserve both files. For W12-C copy the same bytes into the diagnostics checkout under `evidence/redacted/W12-C/allocated.json` and `evidence/redacted/W12-C/unallocated.json` respectively. Verify both digests before replay. Remove one resolved entry only from a disposable copy, check the named missing-device diagnosis and replay the original again.

Run `./scripts/check.sh W10-C` or `./scripts/check.sh W17-C`. The [validator](../scripts/verify_operator.py) checks the shape of incident logs, the raw client replay, cost bounds, comparison order, sample coverage and assignment counts. Independently inspect the actual traffic distribution, effective controller actions, redaction and experiment design. Passing does not imply one policy wins.
