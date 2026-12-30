package controller

import (
	"fmt"

	api "github.com/ranjeetk25/gpu-inference-operator/api/v1alpha1"
	apps "k8s.io/api/apps/v1"
	core "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/util/intstr"
	"k8s.io/utils/ptr"
)

const (
	PoolLabel     = "serving.ranjeetkumar.org/pool"
	queueLabel    = "kueue.x-k8s.io/queue-name"
	priorityLabel = "kueue.x-k8s.io/priority-class"
	topologyKey   = "kueue.x-k8s.io/podset-required-topology"
	autoKey       = "serving.ranjeetkumar.org/scale-owner"
	serverImage   = "vllm/vllm-openai:v0.36.0@sha256:690e6f539ad5745f0637f6eb0aff180733778e80c3a15fbed66952b131456aa2"
)

// setOptional removes only our own stale keys. Preserve unrelated metadata.
func setOptional(m *map[string]string, key, value string) {
	if value == "" {
		delete(*m, key)
		if len(*m) == 0 {
			*m = nil
		}
		return
	}
	if *m == nil {
		*m = make(map[string]string)
	}
	(*m)[key] = value
}

func probe(period, failures int32) *core.Probe {
	return &core.Probe{
		ProbeHandler: core.ProbeHandler{HTTPGet: &core.HTTPGetAction{
			Path: "/health", Port: intstr.FromInt32(8000), Scheme: core.URISchemeHTTP}},
		TimeoutSeconds: 2, PeriodSeconds: period, SuccessThreshold: 1, FailureThreshold: failures,
	}
}

// configure owns the server container, claims and explicit policy keys. The
// admission controller may add other containers, labels and pod defaults.
func configure(p *api.GPUInferencePool, d *apps.Deployment) error {
	s := p.Spec
	if (s.MIGProfile == "") == (s.ClaimTemplate == "") {
		return fmt.Errorf("exactly one device mode is required")
	}
	revision, length, seqs, kv := "b968826d9c46dd6066d109eabc6255188de91218", "2048", "8", "4294967296"
	switch s.Model {
	case "Qwen/Qwen3-0.6B":
		revision, length, seqs, kv = "c1899de289a04d12100db370d81485cdf75e47ca", "1024", "4", "536870912"
	case "Qwen/Qwen3-8B":
		if s.MIGProfile == "1g.10gb" {
			return fmt.Errorf("8B BF16 needs more than 10 GB")
		}
	default:
		return fmt.Errorf("model is not pinned")
	}
	setOptional(&d.Labels, PoolLabel, p.Name)
	setOptional(&d.Labels, queueLabel, s.Queue)
	// Never erase admission defaults. CEL protects explicit-to-empty transitions.
	if s.Priority != "" {
		setOptional(&d.Labels, priorityLabel, s.Priority)
	}
	if s.Autoscale {
		setOptional(&d.Annotations, autoKey, "keda")
		if d.Spec.Replicas == nil {
			d.Spec.Replicas = ptr.To[int32](1)
		}
	} else {
		setOptional(&d.Annotations, autoKey, "")
		d.Spec.Replicas = ptr.To(s.Replicas)
	}
	d.Spec.Selector = &metav1.LabelSelector{MatchLabels: map[string]string{PoolLabel: p.Name}}
	d.Spec.ProgressDeadlineSeconds = ptr.To[int32](900)
	d.Spec.Strategy = apps.DeploymentStrategy{Type: apps.RollingUpdateDeploymentStrategyType, RollingUpdate: &apps.RollingUpdateDeployment{
		MaxUnavailable: ptr.To(intstr.FromInt32(0)), MaxSurge: ptr.To(intstr.FromInt32(1))}}
	t := &d.Spec.Template
	setOptional(&t.Labels, PoolLabel, p.Name)
	setOptional(&t.Annotations, topologyKey, s.RequiredTopology)
	t.Spec.AutomountServiceAccountToken = ptr.To(false)
	c := core.Container{
		Name: "server", Image: serverImage, ImagePullPolicy: core.PullIfNotPresent,
		Args: []string{s.Model, "--revision", revision, "--tokenizer-revision", revision,
			"--dtype", "bfloat16", "--max-model-len", length, "--max-num-seqs", seqs,
			"--kv-cache-memory-bytes", kv, "--enforce-eager", "--enable-prefix-caching"},
		Ports: []core.ContainerPort{{Name: "http", ContainerPort: 8000, Protocol: core.ProtocolTCP}},
		Resources: core.ResourceRequirements{
			Requests: core.ResourceList{core.ResourceCPU: resource.MustParse("1"), core.ResourceMemory: resource.MustParse("4Gi")},
			Limits:   core.ResourceList{core.ResourceMemory: resource.MustParse("24Gi")},
		},
		StartupProbe: probe(10, 72), ReadinessProbe: probe(5, 3),
		TerminationMessagePath: core.TerminationMessagePathDefault, TerminationMessagePolicy: core.TerminationMessageReadFile,
		SecurityContext: &core.SecurityContext{AllowPrivilegeEscalation: ptr.To(false)},
	}
	if s.MIGProfile != "" {
		key := core.ResourceName("nvidia.com/mig-" + s.MIGProfile)
		c.Resources.Requests[key] = resource.MustParse("1")
		c.Resources.Limits[key] = resource.MustParse("1")
		t.Spec.ResourceClaims = nil
	} else {
		t.Spec.ResourceClaims = []core.PodResourceClaim{{Name: "accelerator", ResourceClaimTemplateName: ptr.To(s.ClaimTemplate)}}
		c.Resources.Claims = []core.ResourceClaim{{Name: "accelerator"}}
	}
	for i := range t.Spec.Containers {
		if t.Spec.Containers[i].Name == c.Name {
			t.Spec.Containers[i] = c
			return nil
		}
	}
	t.Spec.Containers = append(t.Spec.Containers, c)
	return nil
}

func availability(d *apps.Deployment) (metav1.ConditionStatus, string, string) {
	if d.Generation == 0 || d.Status.ObservedGeneration != d.Generation {
		return metav1.ConditionFalse, "AwaitingObservation", "Waiting for the Deployment controller to observe the latest revision"
	}
	for _, c := range d.Status.Conditions {
		if c.Type == apps.DeploymentProgressing && c.Status == core.ConditionFalse && c.Reason == "ProgressDeadlineExceeded" {
			return metav1.ConditionFalse, "RolloutFailed", "Inspect Pod events and restore the last working pool spec"
		}
	}
	n := ptr.Deref(d.Spec.Replicas, 0)
	if n < 1 || d.Status.Replicas != n || d.Status.UpdatedReplicas != n || d.Status.AvailableReplicas != n || d.Status.ReadyReplicas != n || d.Status.UnavailableReplicas != 0 {
		return metav1.ConditionFalse, "Progressing", "Waiting for all current replicas to be available"
	}
	return metav1.ConditionTrue, "Available", "All current replicas are available"
}
