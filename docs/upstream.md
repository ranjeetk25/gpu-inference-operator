# Tracking a separate upstream change

Keep this repository and the upstream development checkout in separate histories. A passing local controller suite says nothing about the target’s package tests. Use a disposable worktree for a reproducer or a reverted fix. Never reset another contributor’s work.

1. In W18-A, record the current contribution instructions, issue ownership, duplicate search, test target and scope. Keep the idea a proposal.
2. For W18-B through W19-C, record `commit` in the [packet](../evidence/README.md) as this operator tracker's preceding revision. Add an `upstream` object with `repository` (owner/name), `base` (the clean upstream commit) and `head` (your committed reproducer in W18 or proposed PR tip in W19). Use full, distinct lowercase Git IDs. Recheck the base after any rebase.
3. In the upstream checkout check both revisions and run the package’s own declared commands. Use `git diff --no-ext-diff --no-textconv --no-color --no-renames "$base" "$head"` to export the focused patch to a private file. Inspect it for identifiers, secrets, unrelated churn, attribution and licensing. Capture failing runs as well as successes. Test a coverage contribution by injecting the specific fault into a disposable copy. Label that observation as a mutation.
4. Copy only reviewed evidence to `evidence/redacted/W18-B/change.diff` and `evidence/redacted/W18-B/runs.json`, substituting the actual ticket. Include both paths and SHA-256 values in `artifacts`. The transcript is a JSON array. Each row has `stage`, full upstream `revision`, exact `command`, numeric `exit_code` and redacted `output` with the decisive messages. For uncommitted mutations include the starting revision and describe the applied delta in the packet's failure field.

| Stage | Required result |
|---|---|
| `baseline` | Original suite passes at base |
| `red` | The focused reproducer fails for the predicted reason. W18 records the reproducer tip. |
| `control` | Adjacent behavior passes |
| `green` | W19 only. The proposed head passes with the same input. |
| `reverted` | W19 only. Reverting just the fix or restoring a deliberate mutation brings back the predicted failure. |

Keep repeated rows and disclose every skipped platform check. Compare the reviewed diff and transcript to the actual upstream checkout. The local checker reads their saved contents, hashes and revision labels. It cannot establish their origin. W19-C also requires an actual PR in the same target repository, its observed state and a verifiable merge revision for a merge claim. Submissions and outreach require separate approval.
