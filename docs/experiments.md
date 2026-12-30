# Lab sequence and safe failure drills

## Local checks

Run `make envtest` first. Inspect the generated CRD, Helm Role, manager, CPU and queue/KV tests and the rendered upstream objects. `./scripts/chaos.sh` takes one of the names below. Each command exercises a deterministic local failure or policy assertion. The right-hand column describes **additional evidence to collect in a disposable system**. A successful script cannot substitute for it.

| Name | Local assertion | Experiment and recovery |
|---|---|---|
| `starvation` | A simulated borrower holds the owner's unit while reclaim is off. | In an isolated cohort compare disabled reclaim with LowerPriority, hold input order fixed, drain and repeat. Save Workload conditions, quota and queue wait. |
| `preemption` | A protected peer survives. Draining delays reallocation. | Trigger real eviction. Time termination, replacement and readmission. Revert reclaim policy and check all reservations clear. |
| `topology` | The 2+2 split cannot fit a required three-slot group. | Move one simulated slot to make 3+1. Repeat with preferred locality. Check assignment, Pod placement and release separately. |
| `telemetry` | Missing, nonfinite or stale values fail the parser and a fresh sample recovers. | Remove one lab scrape target, record errors, restore fixed count safely and reinstate the target. Require fresh gauges and ready capacity before resuming. |
| `bad-model` | Unpinned names fail and an old available replica cannot mask a failed revision. | For an admitted update, deny access to the new artifact in the sandbox. Observe a probe or rollout failure. Restore access and the last working spec, then verify a fresh response. |
| `picker` | The two rendered policies differ by scorer. A model of fail-closed behavior rejects a missing decision. | Withdraw only the lab EPP backend. Record actual gateway responses, timeouts and both backends after rollback. |

## Queue, claims and topology

Start with Kubernetes 1.37.0, Kueue 0.21.2 and a matching test driver. Inspect the [locked schemas](../config/upstream.lock.json). Use namespaces `lab` and `tenant-b`. Enable Deployment and Job integration and select those namespaces in the Kueue configuration. Set up only simulated nodes for local admission work. [Queues](../config/integrations/queues.yaml) define two one-unit quotas in a cohort. Label eligible test nodes with `lab.ranjeetkumar.org/gpu=mixed`, a rack label and the normal hostname. Check actual allocatable quantities. Wait for active queues, then inspect the admission of individual Deployment Pods. Keep names and priority choices restricted by tenant policy.

The [suspended two-rank Job](../config/integrations/group.yaml) exercises borrowing. A Kueue controller can unsuspend it, so use the example only in the intended isolated namespace. For the separate fragmentation test, increase each nominal GPU quota and borrowing limit to two simulated units, use four slots total, and set Job parallelism and completions to three. Otherwise quota can mask the locality failure. Compare the 2+2 and 3+1 splits, then remove the Job, release borrowed quota and restore both quotas.

For the four-slot W08-B/C test, drain the group first. Set nominal GPU quota and borrowing to two per queue. Confirm CPU and memory quota can fit four requests. Use four simulated slots and single-Pod jobs. Let A admit a protected peer and a regular in-quota job, then two lower-priority borrowers. B requests its two units at a higher priority than the borrowers. Compare reclaim disabled with LowerPriority. In the second trial, delay one victim's shutdown by 20 seconds and measure actual reservation release and next admission. Drain the jobs and restore the original quotas and policy.

An explicit priority can change, but the pool API rejects removal in place. Use a replacement pool to clear a selection. Without a specified priority, preserve a default supplied by admission. Budget surge quota for changes and observe new and old Pod priorities separately.

For the [claim example](../config/integrations/dra.yaml), replace the example class with the driver's advertised class. Inspect ResourceSlices, generated claims, allocation and release. Configure Kueue's DRA mapping for this class and a matching quota before adding a queue to the claim arm. The supplied MIG flavor does not account for a separate DRA resource. Try a missing class and observe which component rejects it. Use the [DRA and topology setup](https://kueue.sigs.k8s.io/v0.21/docs/tasks/manage/setup_dra/) before changing gates. Quota reservation, successful scheduling and device injection are separate milestones.

## Live scaling experiment

Start from [dense](../config/samples/serving_v1alpha1_gpuinferencepool.yaml) in an isolated GPU lab. Verify two schedulable slots, capacity to borrow, model access, device files, GPU injection, Metrics Server, KEDA 2.21.2, DCGM Exporter, kube-state-metrics and a Prometheus target per engine. Keep one GPU worker per Pod. Configure the manager's `PROMETHEUS_URL` through chart values. Require the `namespace=lab,pool=dense` labels for vLLM, `job=gpu-lab` on a dedicated physical DCGM target and unique Pod labels without duplicate scrapes.

1. Start fixed at one warm replica. Set `autoscale: true` and `cpuControl: true` together for the CPU-only arm. Require one scaler and one HPA targeting 60% of the server's CPU request. Capture CPU, queue, cache, count and request traces.
2. Stop load. Set both switches false. Wait for the HPA to disappear, the fixed count to return and the cache to be reset to the same state. For the candidate enable only `autoscale`. Hold model, input, start, offered load and replica bounds fixed.
3. Queue target 5 per replica means `ceil(queue sum / 5)`. KV Value target 0.75 means `ceil(current × mean ratio / 0.75)`. Maximum recommendation wins, clamped to 1–2. HPA tolerance, readiness, sync periods and 180 s downscale stabilization change observed behavior. Never infer actual scaling from a formula. `ignoreNullValues=false` treats an empty vector as an error. A partial or stale vector can still look valid. Require expected per-worker count and freshness separately.
4. Test the scrape outage only in the dedicated lab. Capture failure status, a safe fixed-capacity fallback and recovery. Establish that the old HPA is gone and one endpoint remains reachable before resuming. End the lease on time even on partial results.

Use an existing loopback tunnel to Prometheus on 9090. `./scripts/run.sh W10 cpu 12 /private/location/cpu.jsonl` samples twelve windows, ten seconds apart, inside the [lease guard](../evidence/README.md). Other W10 labels are `queue` and `outage`. The sampler only reads. Drive traffic separately with the [operator load driver](traffic.md) in the same capped interval. For W10 deploy the [internal Service](../config/integrations/dense-client.yaml) and run the load client inside the lab with a loopback proxy to the Service DNS. A port-forward that selects one Pod would defeat the scaling comparison. Verify backend distribution with per-Pod request logs. For W17 send the same client through the test Gateway listener. Use an actual private output path with no existing file. Save deployment and HPA events alongside the samples. Errors remain visible and return a nonzero exit. No daemon, workload or tunnel is created by the sampler. It sums no counters across restarts. The unordered gauge arrays are for aggregate checks. Keep a separately pseudonymized endpoint trace for skew. An absent physical DCGM utilization series on MIG is missing evidence. Do not fill with zero or infer tenant utilization.

Metric sources include the [Prometheus query API](https://prometheus.io/docs/prometheus/latest/querying/api/), [kube-state-metrics](https://github.com/kubernetes/kube-state-metrics/blob/main/docs/metrics/workload/deployment-metrics.md), [cAdvisor](https://github.com/google/cadvisor/blob/master/docs/storage/prometheus.md) and [DCGM 4.9.0](https://github.com/NVIDIA/dcgm-exporter/blob/4.9.0/etc/default-counters.csv).

## Prefix routing extension

Use `make router` to render the locked llm-d-router v1.1.0 gateway chart. `config/router/values.yaml` specifies the estimate-mode prefix scorer. `load-only.yaml` removes it while preserving the load-aware scorer. Both render a fail-closed v1 InferencePool for `serving.ranjeetkumar.org/pool=dense`, port 8000, EPP service `dense-epp` on 9002 and v1 HTTPRoute. The picker config is a file inside the upstream chart, never a stand-alone CRD.

Supply an implementation supporting this backend and external processing, an existing `inference-gateway` in `lab`, trusted EPP transport and payload access. Check Accepted and ResolvedRefs. Before sending traffic, compare the selected Pod UIDs with the controlled Deployment → ReplicaSet → Pod owner chain in the same namespace. In a detached local fixture introduce a foreign same-label Pod. A selector alone includes it. Reject the endpoint set, remove the collision and require two distinct, healthy, owned endpoints. Restrict who can set these labels in the namespace. Set the pool to two fixed replicas without autoscaling. Start with the load-only policy. Reuse the same release name and namespace when switching, never install both simultaneously. Account for the Helm checksum change. Start each arm with a fresh EPP, verify the active hash, replaced Pod UID and drained old endpoints. Keep the input schedule, prefix caching, warmup and worker topology fixed. Alternate arms with matched shared and unique traces. Capture raw client times, counters, errors, queue depth and hashed endpoint identity. A picker estimate is not a measured cache hit.

Use `./scripts/run.sh W17 load 12 /private/location/load.jsonl` for observation only. Alternative arm labels are `prefix` and `outage`. Revert to the load-only policy if errors rise, a worker starves or predeclared tail limits are crossed. Confirm restoration before detaching the route.

## Replay before review

The [physical evidence contract](capture.md) requires matched client and telemetry windows. A run that cannot be attributed or replayed stays open. Reserve at least 25 minutes in W10 and 15 minutes in W17 for export and release.

## Shutdown order

Stop arrivals, preserve redacted traces and drain requests. Remove the test route before the picker. Restore a fixed replica policy and wait out the HPA. Remove the test pools and Job with the operator running. Confirm Deployments, Pods, claims, Workloads, reservations and finalizers are gone. Retire dedicated queue objects, then the manager. Do not remove cluster-wide APIs used by other workloads. Stop local tunnels, run teardown twice, remove the disposable lab and verify the provider inventory and billing independently.
