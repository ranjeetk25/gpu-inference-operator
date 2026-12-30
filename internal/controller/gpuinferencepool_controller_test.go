package controller

import (
	"reflect"
	"slices"
	"strings"
	"testing"

	apps "k8s.io/api/apps/v1"
	core "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/utils/ptr"

	api "github.com/ranjeetk25/gpu-inference-operator/api/v1alpha1"
)

func example(name string) *api.GPUInferencePool {
	return &api.GPUInferencePool{
		ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: "lab"},
		Spec:       api.GPUInferencePoolSpec{Model: "Qwen/Qwen3-8B", MIGProfile: "3g.40gb", Replicas: 1},
	}
}

func TestPolicyRoundTrip(t *testing.T) {
	p := example("dense")
	p.Spec.Queue = "team-a"
	p.Spec.Priority = "urgent"
	p.Spec.RequiredTopology = "kubernetes.io/hostname"
	d := &apps.Deployment{}
	d.Labels = map[string]string{"keep": "true"}
	d.Spec.Template.Spec.Containers = []core.Container{{Name: "mesh"}}
	if err := configure(p, d); err != nil {
		t.Fatal(err)
	}
	server := d.Spec.Template.Spec.Containers[1]
	if d.Labels[priorityLabel] != "urgent" || d.Labels[queueLabel] != "team-a" || d.Spec.Template.Annotations[topologyKey] != p.Spec.RequiredTopology ||
		!slices.Contains(server.Args, "4294967296") || !slices.Contains(server.Args, "b968826d9c46dd6066d109eabc6255188de91218") || !strings.Contains(server.Image, "@sha256:") {
		t.Fatal("lost admission metadata or model pin")
	}
	if q := server.Resources.Limits["nvidia.com/mig-3g.40gb"]; q.Value() != 1 {
		t.Fatal("missing MIG limit")
	}
	p.Spec.Priority, p.Spec.RequiredTopology = "", ""
	// Model an admission-defaulted class on a pool without explicit priority.
	d.Labels[priorityLabel] = "default"
	p.Spec.ClaimTemplate = "h100"
	if err := configure(p, d); err == nil {
		t.Fatal("accepted both request modes")
	}
	p.Spec.MIGProfile = ""
	if err := configure(p, d); err != nil {
		t.Fatal(err)
	}
	pod := d.Spec.Template.Spec
	server = pod.Containers[1]
	if d.Labels["keep"] != "true" || d.Labels[priorityLabel] != "default" || d.Labels[queueLabel] != "team-a" || d.Spec.Template.Annotations[topologyKey] != "" || pod.Containers[0].Name != "mesh" {
		t.Fatal("metadata or foreign sidecar modified")
	}
	if _, ok := server.Resources.Limits["nvidia.com/mig-3g.40gb"]; ok || len(pod.ResourceClaims) != 1 || len(server.Resources.Claims) != 1 ||
		server.Resources.Claims[0].Name != pod.ResourceClaims[0].Name || *pod.ResourceClaims[0].ResourceClaimTemplateName != "h100" {
		t.Fatal("invalid DRA attachment")
	}
	orig := d.DeepCopy()
	if err := configure(p, d); err != nil || !reflect.DeepEqual(orig, d) {
		t.Fatalf("unstable desired state %v", err)
	}
	p.Spec.MIGProfile, p.Spec.ClaimTemplate = "1g.10gb", ""
	if configure(p, d) == nil {
		t.Fatal("accepted an impossible GPU fit")
	}
	p.Spec.Model = "Qwen/Qwen3-0.6B"
	if err := configure(p, d); err != nil || len(d.Spec.Template.Spec.ResourceClaims) > 0 || !slices.Contains(d.Spec.Template.Spec.Containers[1].Args, "536870912") {
		t.Fatalf("tiny smoke recovery failed %v", err)
	}
}

func TestBadRollout(t *testing.T) {
	d := &apps.Deployment{ObjectMeta: metav1.ObjectMeta{Generation: 3}, Spec: apps.DeploymentSpec{Replicas: ptr.To[int32](1)},
		Status: apps.DeploymentStatus{ObservedGeneration: 2, Replicas: 1, UpdatedReplicas: 1, AvailableReplicas: 1, ReadyReplicas: 1}}
	check := func(reason string) {
		t.Helper()
		status, got, _ := availability(d)
		if reason != got || (status == metav1.ConditionTrue) != (reason == "Available") {
			t.Fatalf("want %s got %s %s", reason, got, status)
		}
	}
	check("AwaitingObservation")
	d.Status.ObservedGeneration = 3
	d.Status.UpdatedReplicas = 0
	check("Progressing")
	d.Status.Conditions = []apps.DeploymentCondition{{Type: apps.DeploymentProgressing, Status: core.ConditionFalse, Reason: "ProgressDeadlineExceeded"}}
	check("RolloutFailed")
	d.Generation++
	check("AwaitingObservation")
	d.Status.ObservedGeneration++
	d.Status.Conditions = nil
	d.Status.UpdatedReplicas = 1
	check("Available")
}

func TestTelemetry(t *testing.T) {
	p := example("pool")
	spec := scaleSpec(p, "http://prometheus:9090")
	for i, tr := range spec["triggers"].([]any) {
		trigger := tr.(map[string]any)
		m := trigger["metadata"].(map[string]any)
		if m["ignoreNullValues"] != "false" || m["threshold"] != []string{"5", "0.75"}[i] || trigger["metricType"] != []string{"AverageValue", "Value"}[i] ||
			m["query"] != []string{`sum(vllm:num_requests_waiting{namespace="lab",pool="pool"})`, `avg(vllm:kv_cache_usage_perc{namespace="lab",pool="pool"})`}[i] {
			t.Fatalf("invalid metric contract %v", trigger)
		}
	}
	d := &apps.Deployment{}
	d.Spec.Replicas = ptr.To[int32](2)
	p.Spec.Autoscale = true
	if err := configure(p, d); err != nil || *d.Spec.Replicas != 2 {
		t.Fatalf("overrode an HPA decision %v", err)
	}
}

func TestBadModel(t *testing.T) {
	p := example("demo")
	d := &apps.Deployment{}
	if err := configure(p, d); err != nil {
		t.Fatal(err)
	}
	last := d.DeepCopy()
	p.Spec.Model = "unapproved"
	if configure(p, d) == nil || !reflect.DeepEqual(last, d) {
		t.Fatal("invalid model changed the last good spec")
	}
	p.Spec.Model = "Qwen/Qwen3-8B"
	if err := configure(p, d); err != nil || !reflect.DeepEqual(last, d) {
		t.Fatal("restore failed")
	}
}
