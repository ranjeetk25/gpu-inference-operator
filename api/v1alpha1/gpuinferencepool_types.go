package v1alpha1

import (
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
)

// GPUInferencePoolSpec assigns exactly one device request to each replica.
// +kubebuilder:validation:XValidation:rule="has(self.migProfile) != has(self.claimTemplate)",message="set exactly one of migProfile or claimTemplate"
// +kubebuilder:validation:XValidation:rule="!has(self.migProfile) || self.migProfile != '1g.10gb' || self.model == 'Qwen/Qwen3-0.6B'",message="8B BF16 weights alone exceed 10 GB"
// +kubebuilder:validation:XValidation:rule="(!has(self.priority) && !has(self.requiredTopology)) || has(self.queue)",message="priority and topology require a queue"
// +kubebuilder:validation:XValidation:rule="!has(self.autoscale) || !self.autoscale || self.replicas == 1",message="start automatic scaling at one warm replica"
// +kubebuilder:validation:XValidation:rule="!has(self.cpuControl) || !self.cpuControl || (has(self.autoscale) && self.autoscale)",message="CPU control requires autoscale"
// +kubebuilder:validation:XValidation:rule="!has(oldSelf.priority) || has(self.priority)",message="change an explicit priority or replace the pool to clear it"
type GPUInferencePoolSpec struct {
	// Model selects a pinned checkpoint and a corresponding KV reservation.
	// +kubebuilder:validation:Enum="Qwen/Qwen3-0.6B";"Qwen/Qwen3-8B"
	Model string `json:"model"`

	// Replicas is the fixed size or the initial size before scale handoff.
	// +kubebuilder:validation:Minimum=1
	// +kubebuilder:validation:Maximum=8
	Replicas int32 `json:"replicas"`

	// MIGProfile uses the NVIDIA device plugin's mixed strategy.
	// +kubebuilder:validation:Enum="1g.10gb";"3g.40gb"
	// +optional
	MIGProfile string `json:"migProfile,omitempty"`

	// ClaimTemplate refers to a pre-existing template in this namespace.
	// +kubebuilder:validation:MaxLength=63
	// +kubebuilder:validation:Pattern="^[a-z0-9]([-a-z0-9]*[a-z0-9])?$"
	// +optional
	ClaimTemplate string `json:"claimTemplate,omitempty"`

	// Queue names an administrator-provisioned LocalQueue.
	// +kubebuilder:validation:MaxLength=63
	// +kubebuilder:validation:Pattern="^[a-z0-9]([-a-z0-9]*[a-z0-9])?$"
	// +optional
	Queue string `json:"queue,omitempty"`

	// Priority names a Kueue WorkloadPriorityClass.
	// +kubebuilder:validation:MaxLength=63
	// +kubebuilder:validation:Pattern="^[a-z0-9]([-a-z0-9]*[a-z0-9])?$"
	// +optional
	Priority string `json:"priority,omitempty"`

	// RequiredTopology is applied per Pod, without gang semantics.
	// +kubebuilder:validation:Enum="topology.kubernetes.io/zone";"kubernetes.io/hostname";"lab.ranjeetkumar.org/rack"
	// +optional
	RequiredTopology string `json:"requiredTopology,omitempty"`

	// Autoscale enables a KEDA ScaledObject with queue and KV triggers.
	// +optional
	Autoscale bool `json:"autoscale,omitempty"`

	// CPUControl switches the single ScaledObject to the CPU-only baseline.
	// +optional
	CPUControl bool `json:"cpuControl,omitempty"`
}

type GPUInferencePoolStatus struct {
	// +optional
	ObservedGeneration int64 `json:"observedGeneration,omitempty"`
	// +optional
	AvailableReplicas int32 `json:"availableReplicas,omitempty"`
	// +listType=map
	// +listMapKey=type
	// +optional
	Conditions []metav1.Condition `json:"conditions,omitempty"`
}

// +kubebuilder:object:root=true
// +kubebuilder:subresource:status
// +kubebuilder:validation:XValidation:rule="size(self.metadata.name) <= 48",message="pool name must fit generated identities"
// +kubebuilder:printcolumn:name="Available",type=integer,JSONPath=".status.availableReplicas"
// +kubebuilder:printcolumn:name="Ready",type=string,JSONPath=".status.conditions[?(@.type=='Ready')].status"

// GPUInferencePool controls one namespaced vLLM Deployment.
type GPUInferencePool struct {
	metav1.TypeMeta `json:",inline"`
	// +optional
	metav1.ObjectMeta `json:"metadata,omitzero"`
	// +required
	Spec GPUInferencePoolSpec `json:"spec"`
	// +optional
	Status GPUInferencePoolStatus `json:"status,omitzero"`
}

// +kubebuilder:object:root=true

// GPUInferencePoolList is a list of GPUInferencePool objects.
type GPUInferencePoolList struct {
	metav1.TypeMeta `json:",inline"`
	metav1.ListMeta `json:"metadata,omitzero"`
	Items           []GPUInferencePool `json:"items"`
}

func init() {
	SchemeBuilder.Register(func(s *runtime.Scheme) error {
		s.AddKnownTypes(SchemeGroupVersion, &GPUInferencePool{}, &GPUInferencePoolList{})
		return nil
	})
}
