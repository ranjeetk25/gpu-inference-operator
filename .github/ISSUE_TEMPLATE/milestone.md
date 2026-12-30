---
name: Engineering milestone
about: One bounded experiment or regression with a recovery check
title: "[Wxx-A] "
---

## Hypothesis/Goal

State the failure mechanism, predicted bound, environment, hours, and expected evidence.

## Acceptance Criteria

- [ ] Keep one invariant baseline and record its inputs.
- [ ] Demonstrate a failing case, a change and a restored control.
- [ ] Link the tested commit, scope-labeled evidence and limitations.

## Verification Command

Specify the exact command for this change. Include the applicable packet check.

## Teardown Check

State cost ceiling and expiry before starting. Run `./scripts/teardown.sh` twice. Confirm removal independently for cloud resources.
