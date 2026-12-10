package retrywatch

import (
	"context"
	"encoding/pem"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"sync/atomic"
	"testing"
	"time"

	core "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/watch"
	typed "k8s.io/client-go/kubernetes/typed/core/v1"
	"k8s.io/client-go/rest"
	"k8s.io/client-go/tools/cache"
)

// Exercise the classic LIST/WATCH path without changing process-wide feature gates.
type classicListWatch struct{ *cache.ListWatch }

func (classicListWatch) IsWatchListSemanticsUnSupported() bool { return true }

func TestReflectorReplacesStoreAfterExpiry(t *testing.T) {
	for _, mode := range []string{"http-status", "stream-error"} {
		t.Run(mode, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
			defer cancel()
			store := cache.NewStore(cache.MetaNamespaceKeyFunc)
			var calls atomic.Int32
			obj := func(name, uid, rv string) string {
				return fmt.Sprintf(`{"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":"trial","name":%q,"uid":%q,"resourceVersion":%q}}`, name, uid, rv)
			}
			inStore := func(name, uid, rv string) bool {
				v, found, err := store.GetByKey("trial/" + name)
				if err != nil {
					return false
				}
				if uid == "" {
					return !found
				}
				cm, ok := v.(*core.ConfigMap)
				return ok && string(cm.UID) == uid && cm.ResourceVersion == rv
			}
			const expired = `{"apiVersion":"v1","kind":"Status","status":"Failure","reason":"Expired","code":410}`
			s := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				q := r.URL.Query()
				if r.ProtoMajor != 2 || r.Method != "GET" || r.URL.Path != "/api/v1/namespaces/trial/configmaps" {
					http.Error(w, "unexpected request", 400)
					return
				}
				rv := q.Get("resourceVersion")
				watching := q.Get("watch") == "true"
				w.Header().Set("Content-Type", "application/json")
				switch calls.Add(1) {
				case 1:
					if watching || rv != "0" {
						break
					}
					fmt.Fprintf(w, `{"apiVersion":"v1","kind":"ConfigMapList","metadata":{"resourceVersion":"old-list"},"items":[%s,%s]}`, obj("probe", "old", "a"), obj("vanished", "gone", "b"))
					return
				case 2:
					if !watching || rv != "old-list" || !inStore("probe", "old", "a") || !inStore("vanished", "gone", "b") {
						break
					}
					if mode == "http-status" {
						w.WriteHeader(410)
						fmt.Fprint(w, expired)
					} else {
						fmt.Fprintf(w, `{"type":"ERROR","object":%s}`+"\n", expired)
					}
					return
				case 3:
					if watching || rv != "old-list" {
						break
					}
					fmt.Fprintf(w, `{"apiVersion":"v1","kind":"ConfigMapList","metadata":{"resourceVersion":"fresh-list"},"items":[%s]}`, obj("probe", "replacement", "c"))
					return
				case 4:
					if !watching || rv != "fresh-list" || !inStore("probe", "replacement", "c") || !inStore("vanished", "", "") {
						break
					}
					fmt.Fprintf(w, `{"type":"MODIFIED","object":%s}`+"\n", obj("probe", "replacement", "d"))
					w.(http.Flusher).Flush()
					<-r.Context().Done()
					return
				}
				t.Errorf("unexpected sequence: %s %s", mode, r.URL.RawQuery)
				http.Error(w, "unexpected sequence", 400)
			}))
			s.EnableHTTP2 = true
			s.StartTLS()
			defer s.Close()
			c, err := typed.NewForConfig(&rest.Config{Host: s.URL, TLSClientConfig: rest.TLSClientConfig{CAData: pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: s.Certificate().Raw})}, Proxy: func(*http.Request) (*url.URL, error) { return nil, nil }})
			if err != nil {
				t.Fatal(err)
			}
			cms := c.ConfigMaps("trial")
			lw := classicListWatch{&cache.ListWatch{ListWithContextFunc: func(ctx context.Context, o metav1.ListOptions) (runtime.Object, error) { return cms.List(ctx, o) }, WatchFuncWithContext: func(ctx context.Context, o metav1.ListOptions) (watch.Interface, error) { return cms.Watch(ctx, o) }}}
			r := cache.NewReflector(lw, &core.ConfigMap{}, store, 0)
			done := make(chan struct{})
			go func() { defer close(done); r.RunWithContext(ctx) }()
			defer func() { cancel(); <-done }()
			for !inStore("probe", "replacement", "d") {
				select {
				case <-ctx.Done():
					t.Fatal(ctx.Err())
				case <-time.After(10 * time.Millisecond):
				}
			}
			if calls.Load() != 4 || len(store.List()) != 1 {
				t.Fatal("unexpected final state")
			}
		})
	}
}
