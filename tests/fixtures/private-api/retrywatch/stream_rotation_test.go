package retrywatch

import (
	"context"
	"encoding/pem"
	"fmt"
	"net"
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

func TestStreamDeadlineAndTransportRotation(t *testing.T) {
	ctx, stop := context.WithTimeout(context.Background(), 10*time.Second)
	defer stop()
	type request struct{ site, peer, cursor string }
	requests := make(chan request, 8)
	var selected atomic.Bool
	var dials atomic.Int32
	server := func(site string) *httptest.Server {
		s := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method != "GET" || r.ProtoMajor != 2 {
				http.Error(w, "expected HTTP/2 GET", 400)
				return
			}
			if r.URL.Path == "/readyz" {
				fmt.Fprintf(w, "%s:%s", site, r.RemoteAddr)
				return
			}
			q := r.URL.Query()
			cursor := q.Get("resourceVersion")
			if r.URL.Path != "/api/v1/namespaces/trial/configmaps" || q.Get("watch") != "true" || q.Get("fieldSelector") != "metadata.name=probe" {
				http.Error(w, "unexpected watch", 400)
				return
			}
			select {
			case requests <- request{site, r.RemoteAddr, cursor}:
			case <-r.Context().Done():
				return
			}
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusOK)
			w.(http.Flusher).Flush()
			send := func(rv string) {
				fmt.Fprintf(w, `{"type":"MODIFIED","object":{"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":"trial","name":"probe","uid":"fixture-probe","resourceVersion":%q},"data":{"site":%q}}}`+"\n", rv, site)
				w.(http.Flusher).Flush()
			}
			if site == "home" && cursor == "100" {
				send("101")
			}
			if site == "moscow" && cursor == "101" {
				send("102")
				send("103")
			}
			<-r.Context().Done()
		}))
		s.EnableHTTP2 = true
		s.StartTLS()
		return s
	}
	home := server("home")
	defer home.Close()
	moscow := server("moscow")
	defer moscow.Close()
	client := func() *typed.CoreV1Client {
		cfg := &rest.Config{Host: home.URL, TLSClientConfig: rest.TLSClientConfig{CAData: pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: home.Certificate().Raw})}, Proxy: func(*http.Request) (*url.URL, error) { return nil, nil }, Dial: func(cx context.Context, network, addr string) (net.Conn, error) {
			if selected.Load() {
				addr = moscow.Listener.Addr().String()
			}
			dials.Add(1)
			return (&net.Dialer{}).DialContext(cx, network, addr)
		}}
		return typed.NewForConfigOrDie(cfg)
	}
	original := client()
	var attempts, deadlines atomic.Int32
	rw, err := watchtools.NewRetryWatcherWithContext(ctx, "100", &cache.ListWatch{WatchFuncWithContext: func(cx context.Context, o metav1.ListOptions) (watch.Interface, error) {
		o.FieldSelector = "metadata.name=probe"
		n := attempts.Add(1)
		if n == 3 {
			return client().ConfigMaps("trial").Watch(cx, o)
		}
		if n > 3 {
			return nil, fmt.Errorf("unexpected watch attempt %d", n)
		}
		child, cancel := context.WithTimeout(cx, 1500*time.Millisecond)
		context.AfterFunc(child, func() {
			if child.Err() == context.DeadlineExceeded {
				deadlines.Add(1)
			}
			cancel()
		})
		return original.ConfigMaps("trial").Watch(child, o)
	}})
	if err != nil {
		t.Fatal(err)
	}
	defer rw.Stop()
	next := func(site, cursor string) request {
		t.Helper()
		select {
		case got := <-requests:
			if got.site != site || got.cursor != cursor {
				t.Fatalf("unexpected watch %+v", got)
			}
			return got
		case <-ctx.Done():
			t.Fatal(ctx.Err())
			return request{}
		}
	}
	event := func(site, rv string) {
		t.Helper()
		select {
		case e := <-rw.ResultChan():
			cm, ok := e.Object.(*core.ConfigMap)
			if !ok || e.Type != watch.Modified || cm.ResourceVersion != rv || cm.Data["site"] != site || cm.Name != "probe" || cm.UID != "fixture-probe" {
				t.Fatalf("expected %s event %s", site, rv)
			}
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		}
	}
	first := next("home", "100")
	event("home", "101")
	selected.Store(true)
	checkOriginal := func() {
		t.Helper()
		body, err := original.RESTClient().Get().AbsPath("/readyz").DoRaw(ctx)
		if err != nil || string(body) != "home:"+first.peer {
			t.Fatalf("original HTTP/2 connection unavailable: %v", err)
		}
	}
	checkOriginal()
	second := next("home", "101")
	if second.peer != first.peer || dials.Load() != 1 {
		t.Fatal("first deadline did not reuse original connection")
	}
	checkOriginal()
	next("moscow", "101")
	event("moscow", "102")
	event("moscow", "103")
	checkOriginal()
	if attempts.Load() != 3 || deadlines.Load() != 2 || dials.Load() != 2 {
		t.Fatalf("attempts=%d deadlines=%d dials=%d", attempts.Load(), deadlines.Load(), dials.Load())
	}
}
