# Reproduction and evidence contract

Use Python 3.11+ and Git. Run `./scripts/reproduce.sh` for this repository's local checks. A passing rehearsal never qualifies as a physical result. The default `./scripts/run.sh` cannot rent a host. `./scripts/teardown.sh` may be run repeatedly and leaves submitted evidence intact. For managed infrastructure use the provider's own termination and inventory checks as well.

## A review packet per experiment

Look up the key in [contract.json](contract.json). Run `./scripts/check.sh Wxx-A` with a real key. It fails until `evidence/Wxx-A.json` and the referenced files are present. All paths are relative to the repository root. Use regular, nonempty files. Each packet contains these fields.

| Keys | Contents |
|---|---|
| `issue`, `scope`, `type` | Exact key, scope and type from the contract. A local analysis of earlier hardware data must reference that original capture. |
| `commit` | Full lower-case SHA of the tested local checkout in the history of HEAD. For a separate upstream contribution use the local tracking revision here and supply both upstream revisions separately. Attach observations in a later commit. |
| `predicted_utc`, `observed_utc` | ISO 8601 UTC strings in that order. Save the prediction before the experiment. |
| `prediction`, `control`, `failure`, `restored` | Specific, distinct descriptions with inputs, a numerical bound, observed units, a negative case, and the recovery check. |
| `command`, `teardown` | Exact reproduction command without credentials, then what was removed and how you checked. |
| `redacted`, `teardown_verified` | Boolean true only after manual verification. |
| `artifacts` | Object mapping paths to SHA-256 hex digests. Include each required path from the contract. For an ADR attach a decision in `docs/`. Always include the actual source record, such as the test log. |

For `Benchmark-JSON` and all `physical-gpu` packets, set `observations` to the path of a JSON array. Include at least two arms. Each observation has `arm`, `metric`, `unit`, numeric `value` and `raw`, a path to its original capture. Hash both index and raw files. Retain failures, censored requests, sample counts and the exact aggregation code. Provide the raw format expected by the repository. The observation index is a companion.

Physical runs additionally require `hardware` with `sku`, integer `gpu_count`, `driver`, `cuda`, `engine` and `allocation` strings describing versions and partitioning. For serving include `model_revision` and `precision` matching the primary 8B BF16 lane. Attach a sanitized `spend` object with `week_billed_minutes`, `peak_host_usd_per_hour`, `week_usd`, `month_usd`, integer `resources_remaining` (zero) and `provider_termination_verified` (true). Use cumulative figures, including shared sessions. Keep invoices and provider identifiers private.

For W18-B through W19-C, also follow [the separate upstream history and evidence rules](../docs/upstream.md).

For `Upstream-PR` include `url` and `state` (`draft`, `open`, `merged` or `closed`). Add the full `merge_commit` only for a merge. A proposal stays in the local backlog. The check is structural. A reviewer still needs to inspect the upstream state, raw data, scope and conclusions. Passing never publishes or closes an issue.

The repository checks physical evidence with [the replay validator](../scripts/verify_operator.py). Keep all cited source files in the artifact map. Read the repository lab instructions for the additional fields.

## Bound an existing rental

Minimum minutes for export, rollback and provider termination are W10 · 25 min, W17 · 15 min. The wrapper stops work before this reserve begins.

1. Run `python3 scripts/budget.py rehearse Wxx` for a supported key. It runs the default dry path and two local teardowns. Keep the printed fingerprint with the rehearsed commit. After any workload change, rehearse again. Test the provider-specific deletion path independently, including retained disks and endpoints.
2. Before renting, count boot, warmup, export, retries, cleanup, storage and rounding. Read `CAPS` in [budget.py](../scripts/budget.py) as minutes, whole-host USD/h and maximum all-in USD. Refuse an unverifiable rate, shared host where exclusive control is required, or an account without an independently enforced expiry. Enforce a combined USD 50 ceiling per IST calendar month across labs. The lease and its rounded billing interval must end in the starting IST month. Never run overlapping leases. Tuesday is off.
3. On the isolated host point `GPU_LEASE` at an owner-only regular JSON file (mode 0600) outside this checkout. Populate the following fields from the provider and private ledger. Never put credentials in the record.

```text
week, rehearsal_sha256                  strings
started_utc, provider_stop_utc          ISO 8601 UTC timestamps
billing_increment_minutes               positive integer
cleanup_minutes                         integer, respect the minimum below
host_usd_per_hour, extra_ceiling_usd    whole-host amounts
week_prior_billed_minutes               integer including earlier attempts
week_prior_usd, month_prior_usd         actual prior costs across repositories
independent_expiry_verified             boolean
provider_cleanup_tested                 boolean
exclusive_lab_verified                  boolean
```

4. Use the repo's guarded `run.sh` interface. A local process deadline ends before provider expiry. It cannot stop remote containers, an independent session, or billing. Never start these outside the budgeted interval. On interruption, stop all workers and remote services, export the partial record and terminate the provider resources immediately.
5. Verify zero remaining resources twice, including storage and addresses. Record actual spend even on failure. Reconcile any late charges before another run. No automatic retry. Check raw files for account IDs, routes, tokens, handles, private addresses, hostnames and prompts before sharing.

The fingerprint detects changes in the three wrapper scripts. It does not prove the truth of a lease, an external deletion or the performance of any device.
