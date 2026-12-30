# Replayable traffic for scaling and prefix routing

Use Python 3.11 or newer from the repository root. The driver uses the standard library and [the local budget guard](../scripts/budget.py). It never provisions a host or opens a public listener.

## Check the client without renting hardware

```sh
python3 -B scripts/test_traffic.py
python3 -B scripts/test_physical.py
```

The first suite binds a disposable server on `127.0.0.1`. It splits streaming frames, overlaps requests and returns an intentional HTTP 503. The second replays synthetic windows against the evidence checker. Neither test demonstrates model performance, routing or a real scale event.

## Freeze the experiment before collecting

Use [the lab setup and reset steps](experiments.md) and [capture checklist](capture.md). Record a prediction, tail limits, model and image digests, host topology, scorer or scaler config, offered rate, count and seeds before launch. Check clock synchronization on all collectors. Keep the following conditions fixed within a pair.

| Week | Traffic | Trial 1, seed 17 | Trial 2, seed 18 |
|---|---|---|---|
| W10 | `unique`, 512 varied tokens | `cpu` then `queue` | `queue` then `cpu` |
| W17 | `shared`, common 1,024-token stem plus independent 128-token tail | `load` then `prefix` | `prefix` then `load` |
| W17 | `unique`, independent 1,024-token stem and 128-token tail | `load` then `prefix` | `prefix` then `load` |

For W10 start with one warm worker, allow two and hand off scaler ownership between windows. For W17 hold two workers fixed, restore equivalent cache state and confirm a fresh active picker UID and expected configuration hash before **each** window. Record shifts in prefix-hit counters separately. A scorer's estimate alone cannot establish reuse.

The default schedule offers 120 measured arrivals over 30 seconds. W17 spaces requests at four per second. W10 sends the first 30 at eight per second and the remainder at four per second, leaving idle time inside the same horizon for drain. Declare a longer W10 horizon in advance if needed to observe scheduling, loading or stabilization. If the window closes before a replica becomes ready, report that limitation. Allowed settings are 1–1,200 arrivals, 0.5–64 requests per second, at most 300 seconds and a 32-bit unsigned seed. Use the same Python version, rate and count throughout. Use seed 17 throughout the first trial and 18 throughout the second trial. Other seeds are for exploratory runs only.

## Connect only inside the isolated lab

- W10 uses a private loopback TCP relay on port 8000 to [dense-client](../config/integrations/dense-client.yaml) at `dense-client.lab.svc:8000`. Open a fresh upstream socket per incoming connection so the ClusterIP can select a worker. A Kubernetes Service port-forward pins traffic to one Pod and invalidates this comparison.
- W17 uses a loopback relay on port 8080 to the lab Gateway's HTTP listener. Verify that the route accepts the loopback Host header and reaches the intended InferencePool. Check both owned endpoints.
- Both relays must pass streaming data immediately and preserve `X-Request-Id`. Disable retries, caching, response compression, body logging and buffering. The client speaks plaintext HTTP/1.1 to `127.0.0.1` only. Provide any required protected upstream transport in the trusted relay. Keep Prometheus reachable on loopback port 9090.

Serve `Qwen/Qwen3-8B` in BF16 using the [pinned tokenizer](https://huggingface.co/Qwen/Qwen3-8B/blob/b968826d9c46dd6066d109eabc6255188de91218/tokenizer.json). The driver sends text made of space-prefixed capitals so the picker sees a real text prefix. It checks every echoed prompt ID against the pinned alphabet. Confirm dtype and model revision independently from deployment records.

The [vLLM v0.36.0 completions route](https://github.com/vllm-project/vllm/blob/v0.36.0/vllm/entrypoints/openai/completion/api_router.py#L30-L52) accepts `POST /v1/completions`. The [request schema](https://github.com/vllm-project/vllm/blob/v0.36.0/vllm/entrypoints/openai/completion/protocol.py#L50-L174) supports streaming, `return_token_ids`, `ignore_eos`, `add_special_tokens=false` and `max_tokens=64`. Each request uses temperature zero and one choice. The [streaming implementation](https://github.com/vllm-project/vllm/blob/v0.36.0/vllm/entrypoints/openai/completion/serving.py#L496-L671) supplies first-choice prompt IDs, output ID deltas and, with usage enabled, a final usage event. The client requires 64 decoded IDs, a length finish, exact usage and `[DONE]`.

## Collect one window at a time

Rehearse the relevant week with `python3 -B scripts/budget.py rehearse W10` or `W17`. Follow the [lease instructions](../evidence/README.md), including independent expiry, verified cleanup and a private `GPU_LEASE` file of mode 0600. Set `OUT` to an existing private directory outside the checkout in both shells. Reuse the original start time and deadline throughout a rental.

| Week | Maximum rental | Maximum hourly price | Total ceiling | Reserve for export and release |
|---|---:|---:|---:|---:|
| W10 | 120 min | $10 | $20 | 25 min |
| W17 | 60 min | $10 | $10 | 15 min |

Start the sampler in one terminal **before** priming. After the first complete sample, run the matching client in another terminal. Let sampling continue through drain. Each example illustrates the first window of its own week.

```sh
# W10 sampler
./scripts/run.sh W10 cpu 12 "$OUT/w10-cpu-unique-1-metrics.jsonl"

# W10 client in the other terminal
python3 -B scripts/budget.py W10 -- python3 -B scripts/traffic.py \
  W10 cpu unique "$OUT/w10-cpu-unique-1.jsonl" --port 8000 --seed 17 --count 120 --rate 4
```

```sh
# W17 sampler
./scripts/run.sh W17 load 12 "$OUT/w17-load-shared-1-metrics.jsonl"

# W17 client in the other terminal
python3 -B scripts/budget.py W17 -- python3 -B scripts/traffic.py \
  W17 load shared "$OUT/w17-load-shared-1.jsonl" --port 8080 --seed 17 --count 120 --rate 4
```

Change the arm, pattern, repeat, filenames and seed according to the table. Keep one sampler per window and avoid overlap. Twelve ten-second samples span roughly 110 seconds. Allow at least 7 min 20 s of sampling in W10 or 14 min 40 s in W17, plus setup, resets, failures, checks and teardown. Extend sampling for a longer schedule. The client requires more than the configured horizon plus 63 seconds before the workload deadline. That covers three preparation requests, a final drain of up to 15 seconds and a small margin. The default requires over 93 seconds. The guard can end a process, while independent provider controls must end billing.

## Interpret and replay

The client writes a fresh, owner-only JSONL file and flushes every record. `cold` is the first client probe. Verify a physical cold state separately. One `warmup` and one `prime` follow serially. Only the shared W17 prime uses the measured common stem. Preparation has its own timing and never enters the measured percentiles or goodput.

The `window` marker starts a monotonic clock aligned to UTC. Open-loop arrivals follow scheduled offsets even when earlier requests remain unfinished. The client records excess concurrency above 64 as `client_busy` and dispatch lag over 100 ms as `client_late`. Every request carries its planned offset, dispatch time, prompt digest, opaque request ID, received chunks as `[offset_ns, token_count]`, end time and error. Rows may arrive out of order. The `stop` marker records elapsed time through the later of the horizon and final response. Preserve partial and failed files. Preparation failure, a missing stop or zero successes prevents a valid summary. A measured request error yields a nonzero command exit even when replay produces a summary.

```sh
python3 -B scripts/traffic.py W10 cpu unique "$OUT/w10-cpu-unique-1.jsonl" --replay
```

Offline replay needs no lease or network. `traffic.replay(path, week, arm, pattern)` regenerates the schedule and checks identity, token totals, timestamps and completeness. Compare `trace_sha256` within each pair. It fingerprints the scheduled inputs independently of the arm. Hash each actual file separately for the [evidence packet](capture.md).

- TTFT measures dispatch through the first output token. TPOT divides the time from first to last output token by 63. Times describe client arrivals. Coalescing can obscure per-token timing. A single arrival containing the entire decode fails validation.
- p50, p95 and p99 use nearest rank over successful requests. Report `scheduled`, `completed`, errors and dispatch lag beside them. Check any client saturation before attributing a difference to the cluster.
- Goodput divides completions meeting **both** TTFT ≤ 500 ms and TPOT ≤ 50 ms by measured elapsed seconds including drain. Failures and slow completions earn zero credit. Report `slo_met / scheduled` separately.
- Match completed steady request IDs to independent backend logs within each window. Keep only sanitized counts for `a` and `b`, including zero for an unused W17 endpoint. Reconcile errors separately. Keep the private mapping out of the evidence packet.

Replay checks internal consistency. Independent deployment records, lease receipts, cache counters and backend logs remain essential for interpreting the result.
