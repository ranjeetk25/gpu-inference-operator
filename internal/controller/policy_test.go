package controller

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"

	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/util/workqueue"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
)

// The following scheduling fixtures express an experiment's expected outcome.
// They contain no Kueue controller, kubelet or physical GPU.
type slot struct {
	borrower string
	priority int
	draining bool
}

func reclaim(s *slot, inbound int, enabled bool) string {
	switch {
	case s.borrower == "":
		return "admit"
	case s.draining:
		return "draining"
	case !enabled || s.priority >= inbound:
		return "pending"
	default:
		s.draining = true
		return "evict"
	}
}

func TestStarvation(t *testing.T) {
	for trial := 0; trial < 2; trial++ {
		s := slot{borrower: "batch", priority: 10}
		for tick := 0; tick < 30; tick++ {
			if reclaim(&s, 100, false) != "pending" || s.draining {
				t.Fatal("borrowed quota released without reclaim")
			}
		}
		if reclaim(&s, 100, true) != "evict" {
			t.Fatal("eligible borrower retained quota")
		}
		if reclaim(&s, 100, true) != "draining" {
			t.Fatal("premature admission")
		}
		s = slot{}
		if reclaim(&s, 100, true) != "admit" {
			t.Fatal("owner blocked after release")
		}
	}
}

func TestPreemption(t *testing.T) {
	peer := slot{borrower: "protected", priority: 120}
	victim := slot{borrower: "batch", priority: 10}
	if reclaim(&peer, 100, true) != "pending" || peer.draining {
		t.Fatal("higher priority peer evicted")
	}
	if reclaim(&victim, 100, true) != "evict" {
		t.Fatal("no victim")
	}
	for tick := 0; tick < 10; tick++ {
		if reclaim(&victim, 100, true) != "draining" {
			t.Fatal("double allocation during eviction")
		}
	}
	victim = slot{}
	if reclaim(&victim, 100, true) != "admit" {
		t.Fatal("quota not released")
	}
	victim = slot{borrower: "interactive", priority: 100}
	if reclaim(&victim, 10, true) != "pending" {
		t.Fatal("lower priority work interrupted owner")
	}
	victim = slot{}
	if reclaim(&victim, 10, true) != "admit" {
		t.Fatal("borrower stuck after withdraw")
	}
}

func TestTopology(t *testing.T) {
	fits := func(a, b, n int, required bool) bool {
		if required {
			return max(a, b) >= n
		}
		return a+b >= n
	}
	if fits(2, 2, 3, true) || !fits(2, 2, 3, false) || !fits(3, 1, 3, true) {
		t.Fatal("fragmentation ignored")
	}
	if fits(2, 1, 3, true) {
		t.Fatal("removed inventory still counted")
	}
}

// Simulate only failure policy, never claim to execute the endpoint picker.
func TestPicker(t *testing.T) {
	choose := func(reachable bool, candidates []string) (string, error) {
		if !reachable || len(candidates) == 0 {
			return "", errors.New("no picker decision")
		}
		return candidates[0], nil
	}
	for _, healthy := range []string{"a", "b"} {
		if dst, err := choose(false, []string{healthy}); err == nil || dst != "" {
			t.Fatal("failed open")
		}
		if dst, err := choose(true, []string{healthy}); err != nil || dst != healthy {
			t.Fatal("recovery failed")
		}
	}
}

type stalledClient struct {
	client.Client
	started chan struct{}
	once    sync.Once
}

func (c *stalledClient) Get(ctx context.Context, key client.ObjectKey, obj client.Object, opts ...client.GetOption) error {
	c.once.Do(func() { close(c.started) })
	<-ctx.Done()
	return ctx.Err()
}

func TestCancelStalledReadAndDeduplicate(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	q := workqueue.NewTyped[types.NamespacedName]()
	defer q.ShutDown()
	a := types.NamespacedName{Namespace: "one", Name: "dense"}
	b := types.NamespacedName{Namespace: "two", Name: "dense"}
	for i := 0; i < 1000; i++ {
		q.Add(a)
		q.Add(b)
	}
	if q.Len() != 2 {
		t.Fatal("unique key count")
	}
	key, shutdown := q.Get()
	if shutdown || key != a {
		t.Fatal("queue order")
	}
	c := &stalledClient{started: make(chan struct{})}
	r := &GPUInferencePoolReconciler{Client: c}
	result := make(chan error, 1)
	go func() {
		_, err := r.Reconcile(ctx, ctrl.Request{NamespacedName: key})
		q.Done(key)
		result <- err
	}()
	select {
	case <-c.started:
	case <-ctx.Done():
		t.Fatal("read did not start")
	}
	for i := 0; i < 100; i++ {
		q.Add(a)
	}
	other, _ := q.Get()
	if other != b || q.Len() != 0 {
		t.Fatal("blocked unrelated namespace or duplicated active key")
	}
	q.Done(other)
	cancel()
	select {
	case err := <-result:
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("got %v", err)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("worker leak")
	}
	if q.Len() != 1 {
		t.Fatal("lost dirty key")
	}
	retry, _ := q.Get()
	if retry != a {
		t.Fatal("wrong retry")
	}
	q.Done(retry)
}
