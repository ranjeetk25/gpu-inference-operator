package main

import (
	"fmt"
	"net/url"
	"os"

	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/util/validation"
	clientgoscheme "k8s.io/client-go/kubernetes/scheme"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/cache"
	"sigs.k8s.io/controller-runtime/pkg/healthz"
	"sigs.k8s.io/controller-runtime/pkg/log/zap"
	metrics "sigs.k8s.io/controller-runtime/pkg/metrics/server"

	servingv1alpha1 "github.com/ranjeetk25/gpu-inference-operator/api/v1alpha1"
	"github.com/ranjeetk25/gpu-inference-operator/internal/controller"
	// +kubebuilder:scaffold:imports
)

func run() error {
	namespace := os.Getenv("WATCH_NAMESPACE")
	if len(validation.IsDNS1123Label(namespace)) > 0 {
		return fmt.Errorf("set WATCH_NAMESPACE to one lab namespace")
	}
	prom := os.Getenv("PROMETHEUS_URL")
	if prom != "" {
		u, err := url.Parse(prom)
		if err != nil || u.Hostname() == "" || (u.Scheme != "http" && u.Scheme != "https") || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
			return fmt.Errorf("invalid manager PROMETHEUS_URL")
		}
	}
	scheme := runtime.NewScheme()
	if err := clientgoscheme.AddToScheme(scheme); err != nil {
		return err
	}
	if err := servingv1alpha1.AddToScheme(scheme); err != nil {
		return err
	}
	// +kubebuilder:scaffold:scheme
	cfg, err := ctrl.GetConfig()
	if err != nil {
		return err
	}
	mgr, err := ctrl.NewManager(cfg, ctrl.Options{
		Scheme:                 scheme,
		Cache:                  cache.Options{DefaultNamespaces: map[string]cache.Config{namespace: {}}},
		Metrics:                metrics.Options{BindAddress: "127.0.0.1:8080"},
		HealthProbeBindAddress: ":8081",
	})
	if err != nil {
		return err
	}
	if err := (&controller.GPUInferencePoolReconciler{Client: mgr.GetClient(), Scheme: mgr.GetScheme(), PrometheusURL: prom}).SetupWithManager(mgr); err != nil {
		return err
	}
	// +kubebuilder:scaffold:builder
	if err := mgr.AddHealthzCheck("healthz", healthz.Ping); err != nil {
		return err
	}
	if err := mgr.AddReadyzCheck("readyz", healthz.Ping); err != nil {
		return err
	}
	return mgr.Start(ctrl.SetupSignalHandler())
}

func main() {
	ctrl.SetLogger(zap.New(zap.UseDevMode(false)))
	if err := run(); err != nil {
		ctrl.Log.Error(err, "Controller stopped")
		os.Exit(1)
	}
}
