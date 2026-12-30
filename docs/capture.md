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

## Assemble after deletion

Follow [the common packet format](../evidence/README.md). Put reviewed captures under `evidence/redacted/`. Attach every path and SHA-256 in `artifacts`. Preserve the originals privately. Capture UTC times from synchronized clocks. The first sample precedes dispatch and the last follows drain, with at least three complete ten-second samples. W10 allows up to two incomplete transition samples and requires at least four complete per incomplete sample. W17 requires a stable pair throughout. No complete window can silently bridge a counter reset. Keep failures even if the packet is inconclusive.

Add `operator_windows` in time order. Supply one object per window with `arm`, `pattern`, `repeat` (1 or 2), `traffic`, `metrics` and `backends` (paths). W17 also requires `config_sha256` of the active picker configuration and `picker_sha256` of the new picker Pod UID for each rollout. Use the same config per scorer across trials. In the common observation index set `arm` to the slash-joined values such as `cpu/unique/1`. Include these two replayed rows per window and set `raw` to its traffic path.

| Metric | Unit | Check |
|---|---|---|
| `ttft_p95_ms` | `ms` | Recomputed p95 for the window |
| `goodput_rps` | `req/s` | Recomputed qualifying rate including drain |

For each week add `control_log` and `fault_log` paths. Each points to a JSON object whose `kind` is that field name and whose `events` contains at least two distinct redacted observations as objects. Include timestamp, condition and measured values. In W10 use the control log for desired vs available and HPA events. Use the fault log for missing scrapes, fixed fallback and recovery. W10 additionally requires `allocated_cdi` and `unallocated_cdi` paths using the same envelope. Record the device inventory, allocation decision and access probe for W12. In W17 include route status, endpoint count, activation, a hot-worker incident, recovery and actual prefix-hit counter deltas. Missing cache information precludes causal attribution. Keep partial results labeled separately.

Run `./scripts/check.sh W10-C` or `./scripts/check.sh W17-C`. The [validator](../scripts/verify_operator.py) checks the shape of incident logs, the raw client replay, cost bounds, comparison order, sample coverage and assignment counts. Independently inspect the actual traffic distribution, effective controller actions, redaction and experiment design. Passing does not imply one policy wins.
