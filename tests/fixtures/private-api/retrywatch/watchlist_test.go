package retrywatch

import (
	"context"
	"encoding/pem"
	"fmt"
	core "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/watch"
	typed "k8s.io/client-go/kubernetes/typed/core/v1"
	"k8s.io/client-go/rest"
	"k8s.io/client-go/tools/cache"
	"net/http"
	"net/http/httptest"
	"net/url"
	"sync/atomic"
	"testing"
	"time"
)

// Record every publication, not just samples of the final cache contents.
type publicationStore struct {
	cache.Store
	publishes atomic.Int32
}

func (s *publicationStore) Replace(items []interface{}, rv string) error {
	s.publishes.Add(1)
	if len(items) != 1 || rv != "complete" {
		return fmt.Errorf("unexpected snapshot %q with %d items", rv, len(items))
	}
	cm := items[0].(*core.ConfigMap)
	if cm.Name != "final" || cm.ResourceVersion != "c" {
		return fmt.Errorf("unexpected snapshot member %s", cm.Name)
	}
	return s.Store.Replace(items, rv)
}

func TestWatchListIncompleteSnapshot(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	store := &publicationStore{Store: cache.NewStore(cache.MetaNamespaceKeyFunc)}
	if err := store.Add(&core.ConfigMap{ObjectMeta: metav1.ObjectMeta{Name: "prior", Namespace: "trial"}}); err != nil {
		t.Fatal(err)
	}
	var calls atomic.Int32
	unchanged := func() bool {
		keys := store.ListKeys()
		return store.publishes.Load() == 0 && len(keys) == 1 && keys[0] == "trial/prior"
	}
	lw := watchListSource(t, &calls, unchanged, nil)
	r := cache.NewReflector(lw, &core.ConfigMap{}, store, 0)
	done := make(chan struct{})
	go func() { defer close(done); r.RunWithContext(ctx) }()
	defer func() { cancel(); <-done }()
	for {
		v, found, _ := store.GetByKey("trial/final")
		if found && v.(*core.ConfigMap).ResourceVersion == "later" {
			break
		}
		select {
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		case <-time.After(5 * time.Millisecond):
		}
	}
	if calls.Load() != 2 || store.publishes.Load() != 1 || len(store.List()) != 1 {
		t.Fatal("unexpected final state")
	}
}

// An optional barrier lets the consumer acknowledge the initial callback before
// the server emits the live update; there is no timing-based callback ordering.
func watchListSource(t *testing.T, calls *atomic.Int32, unchanged func() bool, beforeUpdate <-chan struct{}) *cache.ListWatch {
	s := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		if r.ProtoMajor != 2 || r.Method != "GET" || r.URL.Path != "/api/v1/namespaces/trial/configmaps" || q.Get("watch") != "true" || q.Get("sendInitialEvents") != "true" || q.Get("resourceVersionMatch") != "NotOlderThan" || q.Get("allowWatchBookmarks") != "true" || q.Get("resourceVersion") != "" || !unchanged() {
			http.Error(w, "unexpected request or published partial state", 400)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		event := func(kind, name, rv, annotations string) {
			fmt.Fprintf(w, `{"type":%q,"object":{"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":"trial","name":%q,"resourceVersion":%q,"annotations":%s}}}`+"\n", kind, name, rv, annotations)
			w.(http.Flusher).Flush()
		}
		switch calls.Add(1) {
		case 1:
			event("ADDED", "discarded", "a", "{}")
			event("BOOKMARK", "", "ordinary", "{}")
			return // EOF, no initial-events-end marker
		case 2:
			event("ADDED", "final", "c", "{}")
			event("BOOKMARK", "", "complete", `{"k8s.io/initial-events-end":"true"}`)
			if beforeUpdate != nil {
				select {
				case <-beforeUpdate:
				case <-r.Context().Done():
					return
				}
			}
			event("MODIFIED", "final", "later", "{}")
			<-r.Context().Done()
		default:
			http.Error(w, "extra request", 400)
		}
	}))
	s.EnableHTTP2 = true
	s.StartTLS()
	t.Cleanup(s.Close)
	c, err := typed.NewForConfig(&rest.Config{Host: s.URL, TLSClientConfig: rest.TLSClientConfig{CAData: pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: s.Certificate().Raw})}, Proxy: func(*http.Request) (*url.URL, error) { return nil, nil }})
	if err != nil {
		t.Fatal(err)
	}
	lw := &cache.ListWatch{WatchFuncWithContext: func(ctx context.Context, o metav1.ListOptions) (watch.Interface, error) {
		return c.ConfigMaps("trial").Watch(ctx, o)
	}, ListWithContextFunc: func(context.Context, metav1.ListOptions) (runtime.Object, error) {
		t.Error("unexpected LIST fallback")
		return nil, fmt.Errorf("LIST unsupported by fixture")
	}}
	return lw
}
