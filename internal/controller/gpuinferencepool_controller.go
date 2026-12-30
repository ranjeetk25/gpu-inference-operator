package controller

import (
	"context"
	"errors"
	"time"

	apps "k8s.io/api/apps/v1"
	apiequality "k8s.io/apimachinery/pkg/api/equality"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/controller/controllerutil"
	"sigs.k8s.io/controller-runtime/pkg/log"

	api "github.com/ranjeetk25/gpu-inference-operator/api/v1alpha1"
)

const finalizer = "serving.ranjeetkumar.org/drain"

type GPUInferencePoolReconciler struct {
	client.Client
	Scheme        *runtime.Scheme
	PrometheusURL string
	// APIReader bypasses the cache before destructive actions.
	APIReader client.Reader
}

// +kubebuilder:rbac:groups=serving.ranjeetkumar.org,namespace=gpu-inference-operator-system,resources=gpuinferencepools,verbs=get;list;watch;update;patch
// +kubebuilder:rbac:groups=serving.ranjeetkumar.org,namespace=gpu-inference-operator-system,resources=gpuinferencepools/status,verbs=get;update;patch
// +kubebuilder:rbac:groups=serving.ranjeetkumar.org,namespace=gpu-inference-operator-system,resources=gpuinferencepools/finalizers,verbs=update
// +kubebuilder:rbac:groups=apps,namespace=gpu-inference-operator-system,resources=deployments,verbs=get;list;watch;create;update;delete
// +kubebuilder:rbac:groups=keda.sh,namespace=gpu-inference-operator-system,resources=scaledobjects,verbs=get;create;update;delete
// +kubebuilder:rbac:groups=autoscaling,namespace=gpu-inference-operator-system,resources=horizontalpodautoscalers,verbs=get;list;watch

func (r *GPUInferencePoolReconciler) Reconcile(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	p := &api.GPUInferencePool{}
	if err := r.Get(ctx, req.NamespacedName, p); err != nil {
		return ctrl.Result{}, client.IgnoreNotFound(err)
	}
	log.FromContext(ctx).Info("Reconciling pool", "generation", p.Generation, "deleting", p.DeletionTimestamp != nil)
	if p.DeletionTimestamp != nil {
		return r.cleanup(ctx, p)
	}
	if controllerutil.AddFinalizer(p, finalizer) {
		// Persist the cleanup contract before creating children.
		return ctrl.Result{RequeueAfter: time.Second}, r.Update(ctx, p)
	}
	d := &apps.Deployment{}
	err := r.Get(ctx, req.NamespacedName, d)
	create := apierrors.IsNotFound(err)
	switch {
	case err != nil && !create:
		return ctrl.Result{}, err
	case create:
		d.Name, d.Namespace = p.Name, p.Namespace
		if err := controllerutil.SetControllerReference(p, d, r.Scheme); err != nil {
			return ctrl.Result{}, err
		}
	case !metav1.IsControlledBy(d, p):
		return r.report(ctx, p, 0, metav1.ConditionFalse, "NameConflict", "A different owner controls the Deployment", 30*time.Second)
	case d.DeletionTimestamp != nil:
		return r.report(ctx, p, 0, metav1.ConditionFalse, "Deleting", "Waiting for old Deployment deletion", time.Second)
	}
	// The Deployment can disappear independently of its sibling ScaledObject.
	if !p.Spec.Autoscale {
		gone, err := r.removeScaler(ctx, p)
		if err != nil {
			return ctrl.Result{}, err
		}
		if !gone {
			return r.report(ctx, p, d.Status.AvailableReplicas, metav1.ConditionFalse, "ScaleHandoff", "Waiting for scaler and HPA deletion", time.Second)
		}
	}
	conflict, err := r.scaleConflict(ctx, p)
	if err != nil {
		return ctrl.Result{}, err
	}
	if conflict {
		return r.report(ctx, p, d.Status.AvailableReplicas, metav1.ConditionFalse, "ScaleConflict", "Resolve competing horizontal autoscalers before changing replicas", 15*time.Second)
	}
	before := d.DeepCopy()
	if err := configure(p, d); err != nil {
		return ctrl.Result{}, err
	}
	if create {
		err = r.Create(ctx, d)
	} else if !apiequality.Semantic.DeepEqual(before, d) {
		// Update is scoped to the version just read. A stale writer must retry.
		err = r.Update(ctx, d)
	}
	if err != nil {
		return ctrl.Result{}, err
	}
	var poll time.Duration
	if p.Spec.Autoscale {
		if !p.Spec.CPUControl && r.PrometheusURL == "" {
			return r.report(ctx, p, d.Status.AvailableReplicas, metav1.ConditionFalse, "MissingMetricsSource", "Configure the manager Prometheus URL", time.Minute)
		}
		err = r.ensureScaler(ctx, p)
		if err != nil {
			switch {
			case errors.Is(err, foreign):
				return r.report(ctx, p, d.Status.AvailableReplicas, metav1.ConditionFalse, "NameConflict", "A different owner controls the ScaledObject", 30*time.Second)
			case meta.IsNoMatchError(err):
				return r.report(ctx, p, d.Status.AvailableReplicas, metav1.ConditionFalse, "MissingKEDA", "Install the pinned KEDA API first", time.Minute)
			default:
				return ctrl.Result{}, err
			}
		}
		poll = 30 * time.Second // KEDA is optional, so do not register a mandatory watch.
	}
	state, reason, message := availability(d)
	return r.report(ctx, p, d.Status.AvailableReplicas, state, reason, message, poll)
}

func (r *GPUInferencePoolReconciler) report(ctx context.Context, p *api.GPUInferencePool, n int32, state metav1.ConditionStatus, reason, message string, delay time.Duration) (ctrl.Result, error) {
	before := p.DeepCopy()
	p.Status.AvailableReplicas = n
	p.Status.ObservedGeneration = p.Generation
	meta.SetStatusCondition(&p.Status.Conditions, metav1.Condition{Type: "Ready", Status: state, Reason: reason, Message: message, ObservedGeneration: p.Generation})
	result := ctrl.Result{RequeueAfter: delay}
	if apiequality.Semantic.DeepEqual(before.Status, p.Status) {
		return result, nil
	}
	log.FromContext(ctx).Info("Updating pool status", "reason", reason, "available", n, "generation", p.Generation)
	return result, r.Status().Update(ctx, p)
}

func (r *GPUInferencePoolReconciler) cleanup(ctx context.Context, p *api.GPUInferencePool) (ctrl.Result, error) {
	if !controllerutil.ContainsFinalizer(p, finalizer) {
		return ctrl.Result{}, nil
	}
	d := &apps.Deployment{}
	reader := r.APIReader
	if reader == nil {
		reader = r.Client
	}
	err := reader.Get(ctx, client.ObjectKeyFromObject(p), d)
	if err != nil && !apierrors.IsNotFound(err) {
		return ctrl.Result{}, err
	}
	owned := err == nil && metav1.IsControlledBy(d, p)
	wait := ctrl.Result{RequeueAfter: time.Second}
	gone, err := r.removeScaler(ctx, p)
	if err != nil || !gone {
		return wait, err
	}
	if owned {
		return wait, deleteOwned(ctx, r.Client, d)
	}
	controllerutil.RemoveFinalizer(p, finalizer)
	return ctrl.Result{}, r.Update(ctx, p)
}

func (r *GPUInferencePoolReconciler) SetupWithManager(mgr ctrl.Manager) error {
	r.APIReader = mgr.GetAPIReader()
	return ctrl.NewControllerManagedBy(mgr).For(&api.GPUInferencePool{}).
		Owns(&apps.Deployment{}).Named("gpuinferencepool").Complete(r)
}
