# Controller development

This is a single-group, namespaced Kubebuilder 4.16.0 scaffold. Keep the standard cmd, api, internal/controller, config and PROJECT paths. Use Kubebuilder CLI to scaffold any new API or webhook. Preserve all Kubebuilder scaffold markers.

Never hand-edit PROJECT, zz_generated files, generated CRDs under config/crd/bases, config/rbac/role.yaml, generated webhook manifests or the copies under charts. Edit the annotated types or controller markers. Run make manifests and make generate to refresh outputs. After Go changes run make lint-fix, make test and make envtest. Review the generated diff and the assertions for the failure path.

Run e2e only in an explicitly isolated, disposable kind cluster. Local default checks start no workloads on an existing cluster. Keep credentials, private leases and raw identifiers outside the repository. Require real evidence for any operational or performance claim.
