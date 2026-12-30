# From a pool intent to a stream

```mermaid
flowchart TB
  subgraph CP["Control plane"]
    A["GPUInferencePool"] --> B["Scoped Go watch and reconcile"]
    B --> D["Deployment"]
    B --> K["Optional ScaledObject"]
    K --> H["KEDA-owned HPA"]
    H -->|scale| D
    D --> T["Pod template"]
    T --> Q["Kueue per-Pod Workload"]
    Q --> S["Scheduler and device allocation"]
    T --> M["MIG request or DRA claim"]
    M --> S
    P["Prometheus"] --> K
    R["HTTPRoute and InferencePool"] --> E["llm-d endpoint picker"]
  end
  subgraph DP["Data plane"]
    C["Open-loop client"] --> G["Gateway"]
    G --> V["Selected vLLM replica"]
    V --> U["Allocated device and local KV blocks"]
  end
  E -.->|select| G
  S -.->|place| V
  V -.->|queue and KV gauges| P
  U -.->|DCGM observations| P
  X["Failure domain · missing telemetry"] -.-> K
  Y["Failure domain · picker unreachable"] -.-> G
```

## Ownership and retries

The manager requires `WATCH_NAMESPACE`. A watch enqueues a namespaced key. Reconcile re-reads desired state and persists the finalizer first. A child must be controlled by the exact parent UID. A repeated request with the same spec should leave resource versions unchanged. A stale write returns a conflict. The next reconcile reads new state. The API reader bypasses the informer cache before destructive Deployment decisions and HPA checks. Delete preconditions include both UID and resource version. A reused name or detached owner invalidates a stale delete.

`Ready` describes the current Deployment generation. Status carries `observedGeneration` for the pool. Old Ready Pods do not prove a replacement is available. Compare desired, total, updated, ready, available and unavailable counts. A failed deadline is surfaced, never automatically rolled back. Check ScaledObject, HPA conditions and actual request success separately. A healthy rollout cannot certify a working metrics pipeline or a reachable Gateway.

On deletion the operator looks up its ScaledObject even when the Deployment is absent or no longer carries a handoff annotation, waits for the expected HPA during handoff, then deletes the owned Deployment and waits for disappearance. It leaves other owners and cluster policy alone. Garbage collection and Pod termination can lag Deployment deletion. The finalizer is **not a connection-drain guarantee**. Quiesce the route and verify endpoints, active requests, claims and quota separately. Keep the controller running until its finalizers clear. Never remove a stuck finalizer without reconciling child state.

The manager binds controller-runtime Prometheus metrics to `127.0.0.1:8080/metrics` and probes to port 8081. Use a local tunnel to inspect reconcile duration, error counts, queue depth, retries and process memory. Avoid request IDs as metric dimensions. Match key, UID and generation in the diagnostic trail. Run one manager with Recreate strategy. High availability, election, quota authorization and admission hardening remain design extensions.

## What owns each knob?

| Knob | Authoritative component | Boundary |
|---|---|---|
| Pool, model and rollout | Lab controller | One pinned checkpoint. Eager BF16, prefix caching and bounded context. Preserve unrelated sidecars and metadata. |
| Device shape | Administrator and NVIDIA plugin or DRA driver | Mixed-mode `nvidia.com/mig-3g.40gb` or one same-namespace template. Never sum both requests. |
| Borrowing, victim choice and topology | Kueue administrators | Queue and priority labels on the Deployment. Required topology on the Pod template. Independent admissions cannot guarantee gang placement. |
| Desired count | Controller for fixed pools, HPA after handoff | Do not update replicas on the autoscaled path. Detect competing HPAs before writing. Wait for handoff before restoring fixed count. |
| Admission into a request path | Gateway and llm-d-router | The standard InferencePool selects replicas by label. The custom GPUInferencePool expresses desired workload state. |

For the 8B checkpoint, BF16 KV per token is `2 × 36 × 8 × 128 × 2 = 147,456 bytes`. Eight 2,048-token slots need 2.25 GiB of logical cache against a 4 GiB reservation. Add about 15.26 GiB serialized tensor bytes and measured workspace, activation and runtime overhead. Reject the 10 GB slice for 8B. The smoke checkpoint uses 512 MiB of KV. Never infer a throughput threshold from that smoke run.

## Sources

- [controller-runtime 0.25.3](https://github.com/kubernetes-sigs/controller-runtime/blob/v0.25.3/go.mod) and [envtest](https://book.kubebuilder.io/reference/envtest.html)
- [Kueue Deployment behavior](https://kueue.sigs.k8s.io/v0.21/docs/tasks/run/deployment/) and [DRA accounting](https://kueue.sigs.k8s.io/v0.21/docs/concepts/dynamic_resource_allocation/)
- [KEDA CPU](https://keda.sh/docs/2.21/scalers/cpu/) and [Prometheus](https://keda.sh/docs/2.21/scalers/prometheus/) triggers
- [Pinned vLLM signals](https://github.com/vllm-project/vllm/blob/v0.36.0/vllm/v1/metrics/loggers.py) and [router chart](https://github.com/llm-d/llm-d-router/blob/v1.1.0/config/charts/README.md)
