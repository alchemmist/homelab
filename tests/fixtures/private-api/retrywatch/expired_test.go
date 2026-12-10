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
	"k8s.io/apimachinery/pkg/watch"
	typed "k8s.io/client-go/kubernetes/typed/core/v1"
	"k8s.io/client-go/rest"
	"k8s.io/client-go/tools/cache"
	watchtools "k8s.io/client-go/tools/watch"
)

// A fresh snapshot can restore state, not the intervening event sequence.
func TestExpiredCursorNeedsSnapshot(t *testing.T) {
	for _, mode := range []string{"http-status", "stream-error"} {
		t.Run(mode, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
			defer cancel()
			const selector = "metadata.name=probe"
			const status = `{"apiVersion":"v1","kind":"Status","status":"Failure","reason":"Expired","code":410,"message":"fixture history expired"}`
			var calls atomic.Int32
			repeated := make(chan struct{})
			extra := int32(0)
			if mode == "http-status" {
				extra = 1
			}
			s := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				q := r.URL.Query()
				if r.ProtoMajor != 2 || r.Method != "GET" || r.URL.Path != "/api/v1/namespaces/trial/configmaps" || q.Get("fieldSelector") != selector {
					http.Error(w, "unexpected request", 400)
					return
				}
				w.Header().Set("Content-Type", "application/json")
				n := calls.Add(1)
				if n == 2 && extra == 1 && q.Get("watch") == "true" && q.Get("resourceVersion") == "101" {
					w.WriteHeader(410)
					fmt.Fprint(w, status)
					close(repeated)
					return
				}
				if n > 1 {
					n -= extra
				}
				switch n {
				case 1:
					if q.Get("watch") != "true" || q.Get("resourceVersion") != "101" {
						break
					}
					if mode == "http-status" {
						w.WriteHeader(410)
						fmt.Fprint(w, status)
					} else {
						fmt.Fprintf(w, `{"type":"ERROR","object":%s}`+"\n", status)
					}
					return
				case 2:
					if q.Get("watch") != "" || q.Has("resourceVersion") {
						break
					}
					fmt.Fprint(w, `{"apiVersion":"v1","kind":"ConfigMapList","metadata":{"resourceVersion":"snapshot-rv"},"items":[{"metadata":{"name":"probe","namespace":"trial","uid":"new-uid","resourceVersion":"object-rv"},"data":{"value":"replacement"}}]}`)
					return
				case 3:
					if q.Get("watch") != "true" || q.Get("resourceVersion") != "snapshot-rv" {
						break
					}
					fmt.Fprintln(w, `{"type":"MODIFIED","object":{"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":"probe","namespace":"trial","uid":"new-uid","resourceVersion":"event-rv"},"data":{"value":"after"}}}`)
					w.(http.Flusher).Flush()
					<-r.Context().Done()
					return
				}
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
			start := func(rv string) *watchtools.RetryWatcher {
				rw, err := watchtools.NewRetryWatcherWithContext(ctx, rv, &cache.ListWatch{WatchFuncWithContext: func(ctx context.Context, o metav1.ListOptions) (watch.Interface, error) {
					o.FieldSelector = selector
					return cms.Watch(ctx, o)
				}})
				if err != nil {
					t.Fatal(err)
				}
				return rw
			}
			rw := start("101")
			defer rw.Stop()
			if extra == 1 {
				select {
				case <-repeated:
					rw.Stop()
				case <-ctx.Done():
					t.Fatal(ctx.Err())
				}
			} else {
				select {
				case e := <-rw.ResultChan():
					st, ok := e.Object.(*metav1.Status)
					if !ok || e.Type != watch.Error || st.Code != 410 {
						t.Fatalf("unexpected expiry: %#v", e)
					}
				case <-ctx.Done():
					t.Fatal(ctx.Err())
				}
			}
			select {
			case _, open := <-rw.ResultChan():
				if open {
					t.Fatal("expired watcher continued")
				}
			case <-ctx.Done():
				t.Fatal(ctx.Err())
			}
			if calls.Load() != 1+extra {
				t.Fatal("unexpected automatic relist/retry")
			}
			snapshot, err := cms.List(ctx, metav1.ListOptions{FieldSelector: selector})
			if err != nil {
				t.Fatal(err)
			}
			if len(snapshot.Items) != 1 || snapshot.Items[0].UID != "new-uid" || snapshot.Items[0].Data["value"] != "replacement" {
				t.Fatal("invalid snapshot")
			}
			next := start(snapshot.ResourceVersion)
			defer next.Stop()
			select {
			case e := <-next.ResultChan():
				cm, ok := e.Object.(*core.ConfigMap)
				if !ok || e.Type != watch.Modified || cm.UID != snapshot.Items[0].UID || cm.ResourceVersion != "event-rv" || cm.Data["value"] != "after" || calls.Load() != 3+extra {
					t.Fatal("invalid resumed event")
				}
			case <-ctx.Done():
				t.Fatal(ctx.Err())
			}
		})
	}
}
