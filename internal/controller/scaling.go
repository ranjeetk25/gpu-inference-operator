package controller

import (
	"context"
	"errors"
	"fmt"

	autoscaling "k8s.io/api/autoscaling/v2"
	apiequality "k8s.io/apimachinery/pkg/api/equality"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/controller/controllerutil"

	api "github.com/ranjeetk25/gpu-inference-operator/api/v1alpha1"
)

var foreign = errors.New("a same-name resource has another owner")

func scaleObject(p *api.GPUInferencePool) *unstructured.Unstructured {
	u := &unstructured.Unstructured{}
	u.SetGroupVersionKind(schema.GroupVersionKind{Group: "keda.sh", Version: "v1alpha1", Kind: "ScaledObject"})
	u.SetName(p.Name)
	u.SetNamespace(p.Namespace)
	return u
}

// scaleConflict reads fresh HPA state. A matching name alone cannot prove
// ownership. Do not overwrite an existing autoscaler or compete with one.
func (r *GPUInferencePoolReconciler) scaleConflict(ctx context.Context, p *api.GPUInferencePool) (bool, error) {
	reader := r.APIReader
	if reader == nil {
		reader = r.Client
	}
	hpas := &autoscaling.HorizontalPodAutoscalerList{}
	if err := reader.List(ctx, hpas, client.InNamespace(p.Namespace)); err != nil {
		return false, err
	}
	for i := range hpas.Items {
		h := &hpas.Items[i]
		target := h.Spec.ScaleTargetRef
		if target.Kind != "Deployment" || target.Name != p.Name {
			if p.Spec.Autoscale && h.Name == "pool-"+p.Name {
				return true, nil
			}
			continue
		}
		if !p.Spec.Autoscale || h.Name != "pool-"+p.Name {
			return true, nil
		}
		scaler := scaleObject(p)
		err := reader.Get(ctx, client.ObjectKeyFromObject(p), scaler)
		if err != nil {
			if apierrors.IsNotFound(err) || meta.IsNoMatchError(err) {
				return true, nil
			}
			return false, err
		}
		if !metav1.IsControlledBy(scaler, p) || !metav1.IsControlledBy(h, scaler) {
			return true, nil
		}
	}
	return false, nil
}

// The scrape job must attach namespace and pool labels and keep one series
// per replica. A missing sample must never be coerced to a zero queue.
func scaleSpec(p *api.GPUInferencePool, server string) map[string]any {
	filter := fmt.Sprintf("{namespace=%q,pool=%q}", p.Namespace, p.Name)
	trigger := func(metricType, query, threshold string) any {
		return map[string]any{"type": "prometheus", "metricType": metricType,
			"metadata": map[string]any{"serverAddress": server, "query": query, "threshold": threshold, "ignoreNullValues": "false"}}
	}
	triggers := []any{
		trigger("AverageValue", "sum(vllm:num_requests_waiting"+filter+")", "5"),
		trigger("Value", "avg(vllm:kv_cache_usage_perc"+filter+")", "0.75"),
	}
	if p.Spec.CPUControl {
		triggers = []any{map[string]any{"type": "cpu", "metricType": "Utilization", "metadata": map[string]any{"value": "60", "containerName": "server"}}}
	}
	return map[string]any{
		"scaleTargetRef":  map[string]any{"apiVersion": "apps/v1", "kind": "Deployment", "name": p.Name},
		"minReplicaCount": int64(1), "maxReplicaCount": int64(2), "pollingInterval": int64(15),
		"advanced": map[string]any{"horizontalPodAutoscalerConfig": map[string]any{
			"name":     "pool-" + p.Name,
			"behavior": map[string]any{"scaleDown": map[string]any{"stabilizationWindowSeconds": int64(180)}}}},
		"triggers": triggers,
	}
}

func (r *GPUInferencePoolReconciler) ensureScaler(ctx context.Context, p *api.GPUInferencePool) error {
	obj := scaleObject(p)
	err := r.Get(ctx, client.ObjectKeyFromObject(p), obj)
	create := apierrors.IsNotFound(err)
	if err != nil && !create {
		return err
	}
	if !create && !metav1.IsControlledBy(obj, p) {
		return foreign
	}
	if err := controllerutil.SetControllerReference(p, obj, r.Scheme); err != nil {
		return err
	}
	spec := scaleSpec(p, r.PrometheusURL)
	if !create && apiequality.Semantic.DeepEqual(obj.Object["spec"], spec) {
		return nil
	}
	obj.Object["spec"] = spec
	if create {
		return r.Create(ctx, obj)
	}
	return r.Update(ctx, obj)
}

// removeScaler waits for KEDA and its HPA before returning scale ownership.
// In a CRD-less cluster a missing API is safe only if the HPA is gone too.
func (r *GPUInferencePoolReconciler) removeScaler(ctx context.Context, p *api.GPUInferencePool) (bool, error) {
	reader := r.APIReader
	if reader == nil {
		reader = r.Client
	}
	obj := scaleObject(p)
	err := reader.Get(ctx, client.ObjectKeyFromObject(p), obj)
	if err == nil && metav1.IsControlledBy(obj, p) {
		return false, deleteOwned(ctx, r.Client, obj)
	}
	if err != nil && !apierrors.IsNotFound(err) && !meta.IsNoMatchError(err) {
		return false, err
	}
	hpa := &autoscaling.HorizontalPodAutoscaler{}
	key := client.ObjectKey{Namespace: p.Namespace, Name: "pool-" + p.Name}
	// A different scaler controls its own HPA. Never delete either.
	if err == nil && p.DeletionTimestamp != nil {
		return true, nil
	}
	err = reader.Get(ctx, key, hpa)
	if apierrors.IsNotFound(err) {
		return true, nil
	}
	if err != nil {
		return false, err
	}
	if p.DeletionTimestamp != nil {
		// Do not strand deletion on a foreign autoscaler. KEDA owns its own HPA.
		owner := metav1.GetControllerOf(hpa)
		if owner == nil || owner.Kind != "ScaledObject" || owner.Name != p.Name {
			return true, nil
		}
	}
	if hpa.Spec.ScaleTargetRef.Kind != "Deployment" || hpa.Spec.ScaleTargetRef.Name != p.Name {
		return true, nil
	}
	return false, nil
}

func deleteOwned(ctx context.Context, c client.Client, obj client.Object) error {
	if obj.GetDeletionTimestamp() != nil {
		return nil
	}
	uid, version := obj.GetUID(), obj.GetResourceVersion()
	return client.IgnoreNotFound(c.Delete(ctx, obj, client.Preconditions{UID: &uid, ResourceVersion: &version}))
}
