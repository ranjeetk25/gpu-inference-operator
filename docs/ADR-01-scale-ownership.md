# ADR 01 · A single writer for the replica count

**Status** · Proposed for lab evaluation

The first implementation fixes one warm replica unless explicitly asked to scale. A reconciliation loop that rewrites a fixed count after the HPA acts creates two writers. This can make a policy look ineffective even with a correct metric. The pool therefore writes an initial count and hands subsequent changes to one HPA. The CPU and queue/KV arms share one ScaledObject identity.

A separate HPA for each metric would make it difficult to attribute changes. A custom autoscaling loop adds another scheduler and requires rate limiting, tolerance and missing-metric policy. The chosen design uses the HPA's maximum recommendation across two metrics and explicitly waits for handback before resuming fixed writes.

The API suite tests synthetic scale changes, a competing owner and deletion. Live metrics, cold-start lag and tolerance still require hardware. If series are missing or the rollout cannot restore capacity, stop the experiment, disable both optional switches and wait for the HPA and scaler to clear. Restore one warm endpoint and verify the prior request trace. Revisit the policy if request goodput falls at matched cost.
