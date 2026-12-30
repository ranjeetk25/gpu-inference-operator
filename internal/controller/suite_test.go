//go:build envtest

package controller

import (
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	api "github.com/ranjeetk25/gpu-inference-operator/api/v1alpha1"
	apps "k8s.io/api/apps/v1"
	autoscaling "k8s.io/api/autoscaling/v2"
	core "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/util/wait"
	kyaml "k8s.io/apimachinery/pkg/util/yaml"
	clientgo "k8s.io/client-go/kubernetes/scheme"
	"k8s.io/utils/ptr"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/cache"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/envtest"
	metrics "sigs.k8s.io/controller-runtime/pkg/metrics/server"
	// +kubebuilder:scaffold:imports
)

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func TestAPIServer(t *testing.T) {
	if os.Getenv("KUBEBUILDER_ASSETS") == "" {
		t.Fatal("run make envtest")
	}
	isolated := false
	env := &envtest.Environment{
		UseExistingCluster:    &isolated,
		CRDDirectoryPaths:     []string{"../../config/crd/bases", "../../bin/upstream"},
		ErrorIfCRDPathMissing: true,
	}
	cfg, err := env.Start()
	must(t, err)
	t.Cleanup(func() { must(t, env.Stop()) })
	s := runtime.NewScheme()
	must(t, clientgo.AddToScheme(s))
	must(t, api.AddToScheme(s))
	// +kubebuilder:scaffold:scheme
	c, err := client.New(cfg, client.Options{Scheme: s})
	must(t, err)
	ctx := t.Context()
	for _, ns := range []string{"lab", "watched", "tenant-b"} {
		must(t, c.Create(ctx, &core.Namespace{ObjectMeta: metav1.ObjectMeta{Name: ns}}))
	}
	r := &GPUInferencePoolReconciler{Client: c, APIReader: c, Scheme: s, PrometheusURL: "http://prometheus:9090"}
	t.Run("validation", func(t *testing.T) {
		for i, mutate := range []func(*api.GPUInferencePool){
			func(p *api.GPUInferencePool) { p.Spec.ClaimTemplate = "both" },
			func(p *api.GPUInferencePool) { p.Spec.MIGProfile = "" },
			func(p *api.GPUInferencePool) { p.Spec.MIGProfile = "1g.10gb" },
			func(p *api.GPUInferencePool) { p.Spec.RequiredTopology = "kubernetes.io/hostname" },
			func(p *api.GPUInferencePool) { p.Spec.Replicas = 0 },
			func(p *api.GPUInferencePool) { p.Spec.Replicas = 2; p.Spec.Autoscale = true },
			func(p *api.GPUInferencePool) { p.Spec.Model = "broken" },
			func(p *api.GPUInferencePool) { p.Spec.Model = "" },
			func(p *api.GPUInferencePool) { p.Spec.MIGProfile = "wrong" },
			func(p *api.GPUInferencePool) { p.Name = strings.Repeat("a", 49) },
		} {
			p := example("invalid")
			mutate(p)
			if err := c.Create(ctx, p); !apierrors.IsInvalid(err) {
				t.Fatalf("case %d expected Invalid, got %v", i, err)
			}
		}
	})
	t.Run("lifecycle", func(t *testing.T) { testLifecycle(t, r) })
	t.Run("foreign", func(t *testing.T) { testForeign(t, r) })
	t.Run("scaling", func(t *testing.T) { testScaling(t, r) })
	t.Run("recreatedDeploymentHandoff", func(t *testing.T) { testLostAnnotation(t, r, false) })
	t.Run("cleanupLostAnnotation", func(t *testing.T) { testLostAnnotation(t, r, true) })
	t.Run("staleDelete", func(t *testing.T) {
		p := example("stale-delete")
		sync := createAndSync(t, r, p)
		d := &apps.Deployment{}
		key := client.ObjectKeyFromObject(p)
		must(t, c.Get(ctx, key, d))
		stale := d.DeepCopy()
		d.OwnerReferences = nil
		must(t, c.Update(ctx, d))
		if err := deleteOwned(ctx, c, stale); !apierrors.IsConflict(err) {
			t.Fatalf("expected an ownership race conflict, got %v", err)
		}
		must(t, c.Delete(ctx, p))
		sync()
		must(t, c.Get(ctx, key, d))
		if len(d.OwnerReferences) != 0 || d.UID != stale.UID {
			t.Fatal("changed detached child")
		}
	})
	t.Run("priorityTransition", func(t *testing.T) {
		p := example("priority-change")
		p.Spec.Queue, p.Spec.Priority = "interactive", "default"
		must(t, c.Create(ctx, p))
		p.Spec.Priority = "latency"
		must(t, c.Update(ctx, p))
		p.Spec.Priority = ""
		if err := c.Update(ctx, p); !apierrors.IsInvalid(err) {
			t.Fatalf("accepted priority removal: %v", err)
		}
	})
	t.Run("manifests", func(t *testing.T) { testManifests(t, c) })
	t.Run("watch", func(t *testing.T) {
		mgr, err := ctrl.NewManager(cfg, ctrl.Options{Scheme: s, Cache: cache.Options{DefaultNamespaces: map[string]cache.Config{"watched": {}}}, Metrics: metrics.Options{BindAddress: "0"}, HealthProbeBindAddress: "0"})
		must(t, err)
		rec := &GPUInferencePoolReconciler{Client: mgr.GetClient(), Scheme: s}
		must(t, rec.SetupWithManager(mgr))
		watch, cancel := context.WithCancel(ctx)
		stopped := make(chan error, 1)
		go func() { stopped <- mgr.Start(watch) }()
		defer func() {
			cancel()
			select {
			case err := <-stopped:
				must(t, err)
			case <-time.After(15 * time.Second):
				t.Error("manager did not stop")
			}
		}()
		outside := example("inside")
		must(t, c.Create(ctx, outside))
		inside := example("inside")
		inside.Namespace = "watched"
		must(t, c.Create(ctx, inside))
		must(t, wait.PollUntilContextTimeout(ctx, 100*time.Millisecond, 20*time.Second, true, func(ctx context.Context) (bool, error) {
			d := &apps.Deployment{}
			err := c.Get(ctx, client.ObjectKeyFromObject(inside), d)
			if apierrors.IsNotFound(err) {
				return false, nil
			}
			return metav1.IsControlledBy(d, inside), err
		}))
		old := &apps.Deployment{}
		must(t, c.Get(ctx, client.ObjectKeyFromObject(inside), old))
		must(t, c.Delete(ctx, old))
		must(t, wait.PollUntilContextTimeout(ctx, 100*time.Millisecond, 12*time.Second, true, func(ctx context.Context) (bool, error) {
			d := &apps.Deployment{}
			err := c.Get(ctx, client.ObjectKeyFromObject(inside), d)
			if apierrors.IsNotFound(err) {
				return false, nil
			}
			return d.UID != old.UID && metav1.IsControlledBy(d, inside), err
		}))
		if err := c.Get(ctx, client.ObjectKeyFromObject(outside), &apps.Deployment{}); !apierrors.IsNotFound(err) {
			t.Fatalf("namespace leaked %v", err)
		}
	})
}

func createAndSync(t *testing.T, r *GPUInferencePoolReconciler, p *api.GPUInferencePool) func() {
	t.Helper()
	must(t, r.Create(t.Context(), p))
	key := client.ObjectKeyFromObject(p)
	sync := func() {
		t.Helper()
		_, err := r.Reconcile(t.Context(), ctrl.Request{NamespacedName: key})
		must(t, err)
	}
	sync()
	must(t, r.Get(t.Context(), key, p))
	if len(p.Finalizers) != 1 || p.Finalizers[0] != finalizer {
		t.Fatal("missing persisted finalizer")
	}
	sync()
	must(t, r.Get(t.Context(), key, p))
	return sync
}

func testLifecycle(t *testing.T, r *GPUInferencePoolReconciler) {
	ctx := t.Context()
	p := example("lifecycle")
	sync := createAndSync(t, r, p)
	key := client.ObjectKeyFromObject(p)
	d := &apps.Deployment{}
	get := func() { t.Helper(); must(t, r.Get(ctx, key, d)); must(t, r.Get(ctx, key, p)) }
	check := func(reason string) {
		t.Helper()
		c := meta.FindStatusCondition(p.Status.Conditions, "Ready")
		if c == nil || c.Reason != reason || c.ObservedGeneration != p.Generation || p.Status.ObservedGeneration != p.Generation {
			t.Fatalf("expected %s got %+v", reason, p.Status)
		}
	}
	get()
	check("AwaitingObservation")
	p.Spec.Replicas = 2
	must(t, r.Status().Update(ctx, p))
	get()
	if p.Spec.Replicas != 1 {
		t.Fatal("status modified spec")
	}
	p.Status.Conditions[0].Status = metav1.ConditionTrue
	must(t, r.Update(ctx, p))
	get()
	if p.Status.Conditions[0].Status == metav1.ConditionTrue {
		t.Fatal("spec forged ready")
	}
	dv, pv := d.ResourceVersion, p.ResourceVersion
	sync()
	get()
	if d.ResourceVersion != dv || p.ResourceVersion != pv {
		t.Fatalf("write on steady state %s→%s %s→%s", dv, d.ResourceVersion, pv, p.ResourceVersion)
	}
	// envtest has no Deployment controller. Supply explicit synthetic statuses.
	d.Status = apps.DeploymentStatus{ObservedGeneration: d.Generation, Replicas: 1, ReadyReplicas: 1, UpdatedReplicas: 1, AvailableReplicas: 1}
	must(t, r.Status().Update(ctx, d))
	sync()
	get()
	check("Available")
	stale := d.DeepCopy()
	d.Labels["foreign"] = "preserved"
	must(t, r.Update(ctx, d))
	if err := r.Update(ctx, stale); !apierrors.IsConflict(err) {
		t.Fatalf("expected conflict %v", err)
	}
	p.Spec.MIGProfile = ""
	p.Spec.ClaimTemplate = "gpu"
	must(t, r.Update(ctx, p))
	sync()
	get()
	check("AwaitingObservation")
	if len(d.Spec.Template.Spec.ResourceClaims) != 1 || d.Labels["foreign"] != "preserved" {
		t.Fatal("lost DRA or other writer")
	}
	d.Status.ObservedGeneration = d.Generation
	d.Status.Conditions = []apps.DeploymentCondition{{Type: apps.DeploymentProgressing, Status: core.ConditionFalse, Reason: "ProgressDeadlineExceeded"}}
	must(t, r.Status().Update(ctx, d))
	sync()
	get()
	check("RolloutFailed")
	p.Spec = example("lifecycle").Spec
	must(t, r.Update(ctx, p))
	sync()
	get()
	check("AwaitingObservation")
	d.Status.ObservedGeneration = d.Generation
	d.Status.Conditions = nil
	must(t, r.Status().Update(ctx, d))
	sync()
	get()
	check("Available")
	d.Finalizers = []string{"example.org/drain"}
	must(t, r.Update(ctx, d))
	must(t, r.Delete(ctx, p))
	sync()
	sync()
	get()
	if d.DeletionTimestamp == nil || p.DeletionTimestamp == nil || len(p.Finalizers) != 1 {
		t.Fatal("early finalization")
	}
	d.Finalizers = nil
	must(t, r.Update(ctx, d))
	sync()
	sync()
	if err := r.Get(ctx, key, p); !apierrors.IsNotFound(err) {
		t.Fatalf("finalizer stuck %v", err)
	}
	// Recreate under the same name. A stale delete must fail its UID check.
	replacement := &apps.Deployment{ObjectMeta: metav1.ObjectMeta{Name: key.Name, Namespace: key.Namespace}, Spec: stale.Spec}
	must(t, r.Create(ctx, replacement))
	if err := deleteOwned(ctx, r.Client, stale); !apierrors.IsConflict(err) {
		t.Fatalf("stale delete accepted %v", err)
	}
	must(t, r.Get(ctx, key, replacement))
}

func testForeign(t *testing.T, r *GPUInferencePoolReconciler) {
	p := example("collision")
	d := &apps.Deployment{ObjectMeta: metav1.ObjectMeta{Name: p.Name, Namespace: p.Namespace}}
	must(t, configure(p, d))
	must(t, r.Create(t.Context(), d))
	version := d.ResourceVersion
	sync := createAndSync(t, r, p)
	if cond := meta.FindStatusCondition(p.Status.Conditions, "Ready"); cond == nil || cond.Reason != "NameConflict" {
		t.Fatal("accepted foreign child")
	}
	must(t, r.Delete(t.Context(), p))
	sync()
	must(t, r.Get(t.Context(), client.ObjectKeyFromObject(p), d))
	if d.ResourceVersion != version {
		t.Fatal("touched foreign child")
	}
}

func testScaling(t *testing.T, r *GPUInferencePoolReconciler) {
	ctx := t.Context()
	p := example("scale")
	p.Spec.Autoscale = true
	key := client.ObjectKeyFromObject(p)
	sync := createAndSync(t, r, p)
	d := &apps.Deployment{}
	obj := scaleObject(p)
	must(t, r.Get(ctx, key, obj))
	if !metav1.IsControlledBy(obj, p) {
		t.Fatal("wrong scaler ownership")
	}
	rv := obj.GetResourceVersion()
	must(t, r.Get(ctx, key, d))
	d.Spec.Replicas = ptr.To[int32](2)
	must(t, r.Update(ctx, d))
	sync()
	must(t, r.Get(ctx, key, d))
	must(t, r.Get(ctx, key, obj))
	if *d.Spec.Replicas != 2 || obj.GetResourceVersion() != rv {
		t.Fatalf("fighting scaler, replicas %d, versions %s/%s", *d.Spec.Replicas, rv, obj.GetResourceVersion())
	}
	must(t, r.Get(ctx, key, p))
	p.Spec.CPUControl = true
	must(t, r.Update(ctx, p))
	sync()
	must(t, r.Get(ctx, key, obj))
	ts, ok, err := unstructured.NestedSlice(obj.Object, "spec", "triggers")
	if err != nil || !ok || len(ts) != 1 || ts[0].(map[string]any)["type"] != "cpu" {
		t.Fatal("expected CPU baseline")
	}
	hpa := &autoscaling.HorizontalPodAutoscaler{
		ObjectMeta: metav1.ObjectMeta{Name: "pool-" + p.Name, Namespace: p.Namespace},
		Spec: autoscaling.HorizontalPodAutoscalerSpec{
			ScaleTargetRef: autoscaling.CrossVersionObjectReference{Name: p.Name, Kind: "Deployment", APIVersion: "apps/v1"}, MaxReplicas: 2}}
	must(t, r.Create(ctx, hpa))
	must(t, r.Get(ctx, key, p))
	sync()
	must(t, r.Get(ctx, key, p))
	if cond := meta.FindStatusCondition(p.Status.Conditions, "Ready"); cond == nil || cond.Reason != "ScaleConflict" {
		t.Fatal("did not reject a competing HPA")
	}
	p.Spec.CPUControl = false
	p.Spec.Autoscale = false
	must(t, r.Update(ctx, p))
	sync()
	sync()
	must(t, r.Get(ctx, key, d))
	if *d.Spec.Replicas != 2 {
		t.Fatal("wrote during scale handoff")
	}
	if err := r.Get(ctx, key, obj); !apierrors.IsNotFound(err) {
		t.Fatalf("scaler remains %v", err)
	}
	must(t, r.Delete(ctx, hpa))
	sync()
	must(t, r.Get(ctx, key, d))
	if *d.Spec.Replicas != 1 || d.Annotations[autoKey] != "" {
		t.Fatal("manual scaling not restored")
	}
}

func testLostAnnotation(t *testing.T, r *GPUInferencePoolReconciler, deleting bool) {
	ctx := t.Context()
	p := example("handoff-recreate")
	if deleting {
		p.Name = "handoff-cleanup"
	}
	p.Spec.Autoscale = true
	sync := createAndSync(t, r, p)
	key := client.ObjectKeyFromObject(p)
	obj := scaleObject(p)
	must(t, r.Get(ctx, key, obj))
	hpa := &autoscaling.HorizontalPodAutoscaler{
		ObjectMeta: metav1.ObjectMeta{Name: "pool-" + p.Name, Namespace: p.Namespace,
			OwnerReferences: []metav1.OwnerReference{*metav1.NewControllerRef(obj, obj.GroupVersionKind())}},
		Spec: autoscaling.HorizontalPodAutoscalerSpec{
			ScaleTargetRef: autoscaling.CrossVersionObjectReference{Name: p.Name, Kind: "Deployment", APIVersion: "apps/v1"}, MaxReplicas: 2}}
	must(t, r.Create(ctx, hpa))
	d := &apps.Deployment{}
	must(t, r.Get(ctx, key, d))
	must(t, r.Delete(ctx, d))
	p.Spec.Autoscale = false
	must(t, r.Update(ctx, p))
	if deleting {
		must(t, r.Delete(ctx, p))
	}
	sync()
	if err := r.Get(ctx, key, obj); !apierrors.IsNotFound(err) {
		t.Fatalf("lost Deployment hid scaler: %v", err)
	}
	sync()
	must(t, r.Get(ctx, key, p))
	if err := r.Get(ctx, key, d); !apierrors.IsNotFound(err) {
		t.Fatal("another writer still owns scale")
	}
	must(t, r.Delete(ctx, hpa))
	sync()
	if deleting {
		if err := r.Get(ctx, key, p); !apierrors.IsNotFound(err) {
			t.Fatalf("finalizer stranded: %v", err)
		}
		return
	}
	must(t, r.Get(ctx, key, d))
	if *d.Spec.Replicas != 1 || d.Annotations[autoKey] != "" {
		t.Fatal("failed to restore manual scale")
	}
}

func testManifests(t *testing.T, c client.Client) {
	paths, err := filepath.Glob("../../config/integrations/*.yaml")
	must(t, err)
	paths = append(paths, "../../config/samples/serving_v1alpha1_gpuinferencepool.yaml", "../../bin/router.yaml", "../../bin/chart.yaml")
	seen := map[string]int{}
	for _, path := range paths {
		f, err := os.Open(path)
		must(t, err)
		decoder := kyaml.NewYAMLOrJSONDecoder(f, 4096)
		for {
			obj := &unstructured.Unstructured{}
			err = decoder.Decode(obj)
			if errors.Is(err, io.EOF) {
				break
			}
			must(t, err)
			if obj.GetKind() == "" || obj.GetKind() == "CustomResourceDefinition" {
				continue
			}
			if obj.GetNamespace() == "" && !map[string]bool{"ClusterQueue": true, "ResourceFlavor": true, "Topology": true, "WorkloadPriorityClass": true, "ClusterRole": true, "ClusterRoleBinding": true}[obj.GetKind()] {
				obj.SetNamespace("lab")
			}
			if err = c.Create(t.Context(), obj, client.FieldValidation(metav1.FieldValidationStrict)); err != nil {
				t.Errorf("%s %s %s: %v", path, obj.GetKind(), obj.GetName(), err)
			}
			seen[obj.GetKind()]++
		}
		must(t, f.Close())
	}
	for _, kind := range []string{"ClusterQueue", "LocalQueue", "Topology", "ResourceFlavor", "WorkloadPriorityClass", "ResourceClaimTemplate", "GPUInferencePool", "InferencePool", "HTTPRoute", "Service", "Job"} {
		if seen[kind] < 1 {
			t.Errorf("missing %s", kind)
		}
	}
}
