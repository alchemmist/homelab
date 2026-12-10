// A real client-go RetryWatcher against two loopback-only synthetic TLS servers.
package retrywatch

import (
	"context"
	"encoding/pem"
	"fmt"
	core "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/watch"
	typed "k8s.io/client-go/kubernetes/typed/core/v1"
	"k8s.io/client-go/rest"
	"k8s.io/client-go/tools/cache"
	watchtools "k8s.io/client-go/tools/watch"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"sync/atomic"
	"testing"
	"time"
)

func TestResumeAfterStreamEOF(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	release := make(chan struct{})
	requests := make(chan string, 8)
	var successor atomic.Bool
	server := func(site, prev, next string) *httptest.Server {
		s := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			q := r.URL.Query()
			if r.ProtoMajor != 2 || r.Method != "GET" || r.URL.Path != "/api/v1/namespaces/trial/configmaps" || q.Get("watch") != "true" || q.Get("resourceVersion") != prev || q.Get("fieldSelector") != "metadata.name=probe" {
				http.Error(w, "unexpected watch", 400)
				return
			}
			select {
			case requests <- site + ":" + prev:
			case <-r.Context().Done():
				return
			}
			w.Header().Set("Content-Type", "application/json")
			fmt.Fprintf(w, `{"type":"MODIFIED","object":{"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":"trial","name":"probe","uid":"fixture-probe","resourceVersion":%q},"data":{"site":%q}}}`+"\n", next, site)
			w.(http.Flusher).Flush()
			if site == "home" {
				select {
				case <-release:
				case <-r.Context().Done():
				}
				return
			}
			<-r.Context().Done()
		}))
		s.EnableHTTP2 = true
		s.StartTLS()
		return s
	}
	home := server("home", "100", "101")
	defer home.Close()
	moscow := server("moscow", "101", "102")
	defer moscow.Close()
	cfg := &rest.Config{Host: home.URL, TLSClientConfig: rest.TLSClientConfig{CAData: pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: home.Certificate().Raw})}, Proxy: func(*http.Request) (*url.URL, error) { return nil, nil }, Dial: func(ctx context.Context, network, addr string) (net.Conn, error) {
		if successor.Load() {
			addr = moscow.Listener.Addr().String()
		}
		return (&net.Dialer{}).DialContext(ctx, network, addr)
	}}
	c, err := typed.NewForConfig(cfg)
	if err != nil {
		t.Fatal(err)
	}
	rw, err := watchtools.NewRetryWatcherWithContext(ctx, "100", &cache.ListWatch{WatchFuncWithContext: func(ctx context.Context, o metav1.ListOptions) (watch.Interface, error) {
		o.FieldSelector = "metadata.name=probe"
		return c.ConfigMaps("trial").Watch(ctx, o)
	}})
	if err != nil {
		t.Fatal(err)
	}
	defer rw.Stop()
	for i, site := range []string{"home", "moscow"} {
		select {
		case e := <-rw.ResultChan():
			cm, ok := e.Object.(*core.ConfigMap)
			if !ok || e.Type != watch.Modified || cm.ResourceVersion != fmt.Sprint(101+i) || cm.Data["site"] != site {
				t.Fatalf("unexpected %s event %v", site, e.Type)
			}
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		}
		select {
		case got := <-requests:
			if got != fmt.Sprintf("%s:%d", site, 100+i) {
				t.Fatal(got)
			}
		case <-ctx.Done():
			t.Fatal(ctx.Err())
		}
		if i == 0 {
			successor.Store(true)
			close(release)
			home.CloseClientConnections()
		}
	}
}
