package retrywatch

import (
	"context"
	"fmt"
	core "k8s.io/api/core/v1"
	"k8s.io/client-go/tools/cache"
	"sync/atomic"
	"testing"
	"time"
)

func TestInformerCallbacksAfterIncompleteWatchList(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	var requests, callbacks atomic.Int32
	allowUpdate := make(chan struct{})
	lw := watchListSource(t, &requests, func() bool { return callbacks.Load() == 0 }, allowUpdate)
	inf := cache.NewSharedInformer(lw, &core.ConfigMap{}, 0)
	events := make(chan string, 8)
	record := func(s string) {
		callbacks.Add(1)
		select {
		case events <- s:
		case <-ctx.Done():
		}
	}
	key := func(v interface{}) string {
		c := v.(*core.ConfigMap)
		return c.Namespace + "/" + c.Name + ":" + c.ResourceVersion
	}
	reg, err := inf.AddEventHandler(cache.ResourceEventHandlerDetailedFuncs{AddFunc: func(v interface{}, initial bool) { record(fmt.Sprintf("add:%s:%t", key(v), initial)) }, UpdateFunc: func(a, b interface{}) { record("update:" + key(a) + "->" + key(b)) }, DeleteFunc: func(interface{}) { record("delete") }})
	if err != nil {
		t.Fatal(err)
	}
	done := make(chan struct{})
	go func() { defer close(done); inf.RunWithContext(ctx) }()
	defer func() { cancel(); <-done }()
	expect := func(want string) {
		select {
		case got := <-events:
			if got != want {
				t.Fatalf("callback %q, want %q", got, want)
			}
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		}
	}
	expect("add:trial/final:c:true")
	for !reg.HasSynced() {
		select {
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		case <-time.After(time.Millisecond):
		}
	}
	close(allowUpdate)
	expect("update:trial/final:c->trial/final:later")
	cancel()
	<-done
	if requests.Load() != 2 || callbacks.Load() != 2 {
		t.Fatalf("requests=%d callbacks=%d", requests.Load(), callbacks.Load())
	}
}
