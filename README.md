# GPU inference operator

A small Go controller turns one namespaced `GPUInferencePool` into a versioned vLLM Deployment. It chooses a MIG extended resource or a DRA template, passes scheduling policy to Kueue, and can delegate replica count to KEDA. A separate, rendered inference route binds the same Pods to llm-d-router.

**Scope** · This is a lab controller. The included tests exercise a real, disposable Kubernetes API server and etcd. They do not run the Kubernetes scheduler, Kueue, KEDA, an inference Gateway or a GPU server. No measured speedup, production rollout or public release is claimed.

| Question | Local proof | Evidence still required |
|---|---|---|
| Can a retry adopt or destroy someone else's child? | Same-name collision, resourceVersion conflict, stale-UID delete and delayed finalization | Live controller restart and deletion trail |
| Will an older revision appear ready? | Synthetic Deployment statuses exercise a failed rollout and recovery | Probe failures and a measured rollback with real Pods |
| Can a scheduler satisfy the request? | Strict API validation of MIG, DRA, queue, priority, topology and grouped Job examples | Actual Workload admissions, allocations, eviction and post-eviction recovery |
| Does scale ownership change safely? | CPU-only and queue/KV policy, HPA handoff and conflict tests | Matched live load, DCGM, availability and latency traces |
| Does prefix affinity pay? | Pinned chart renders with and without the prefix scorer | Healthy Gateway, EPP failure, skew and paired TTFT windows |

## Reproduce

Use Go 1.26.5, Python 3.11+, Git, curl, tar, Make, Helm 4.3.3 and a compiler for the Go race detector. A cold run needs network access for Go modules, locked CRDs, the upstream chart and pinned envtest assets. Run from this directory.

```sh
./scripts/reproduce.sh
make tools
make generate
git diff --exit-code -- api config charts
make verify
./scripts/chaos.sh bad-model
./scripts/chaos.sh picker
./scripts/teardown.sh
./scripts/teardown.sh
```

`make tools` installs controller-gen and setup-envtest under `bin/`. To reuse an existing v1.37.0 API server and etcd **binary directory**, export `KUBEBUILDER_ASSETS`. The suite forces a new isolated control plane. `make envtest` renders both charts, checks upstream SHA-256 pins and runs the manager watch test. View the two routing policies in `bin/router.yaml` and `bin/load-only.yaml`. Review `bin/chart.yaml` for the local manager. No target installs anything into a cluster.

## Navigate the code

| Path | What to inspect |
|---|---|
| [Pool API](api/v1alpha1/gpuinferencepool_types.go) · [sample](config/samples/serving_v1alpha1_gpuinferencepool.yaml) | Validation including exactly one resource mode and a model-specific fit check |
| [Reconciler](internal/controller/gpuinferencepool_controller.go) · [workload](internal/controller/workload.go) · [scaler](internal/controller/scaling.go) | Ownership, conditions, resource requests, probes, metric units and scale handoff |
| [Integration suite](internal/controller/suite_test.go) · [CI](.github/workflows/ci.yml) | API and chart checks, with synthetic statuses identified in code |
| [Architecture](docs/architecture.md) · [cluster experiments](docs/experiments.md) | Boundaries, prerequisites, baselines, fault drills and recovery |
| [Evidence](evidence/README.md) · [ADR template](docs/ADR-template.md) | Required raw data, spend guard, review and cleanup |

## Before using a cluster

Use only a dedicated disposable cluster with a trusted administrator. Choose one chart release per namespace. The default manager image is local with pull policy `Never`. Build and load it into that sandbox first. For a release supply a reviewed registry digest and matching pull policy. The chart contains a cluster-wide CRD and namespaced RBAC. Kueue policy and router examples are separate administrative inputs. Inspect the router's cluster roles before use. A namespaced controller alone does not isolate mutually hostile tenants.

The example fixed rollout allows one extra Pod and zero unavailable Pods. Plan for a spare device **and quota**. Otherwise a safe, stalled rollout is the expected failure. The controller never changes node partitions, provisions classes or bypasses Kueue. See the [lab sequence](docs/experiments.md) before changing scaling or routing.
