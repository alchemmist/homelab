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

type idleConn struct {
	net.Conn
	expired *atomic.Bool
}

const readIdle = 900 * time.Millisecond

func (c idleConn) Read(p []byte) (int, error) {
	if err := c.SetReadDeadline(time.Now().Add(readIdle)); err != nil {
		return 0, err
	}
	n, err := c.Conn.Read(p)
	if e, ok := err.(net.Error); ok && e.Timeout() {
		c.expired.Store(true)
	}
	return n, err
}

func TestResumeAfterStreamEOF(t *testing.T) {
	resumeWatch(t, false)
}

func TestOtherHTTP2StreamMasksWatchSilence(t *testing.T) {
	resumeWatch(t, true)
}

func resumeWatch(t *testing.T, multiplex bool) {
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	release := make(chan struct{})
	requests := make(chan string, 8)
	var successor, expired atomic.Bool
	var dials atomic.Int32
	var watchPeer atomic.Value
	server := func(site, prev, next string) *httptest.Server {
		s := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if multiplex && r.URL.Path == "/readyz" {
				if site != "home" || r.ProtoMajor != 2 || r.Method != "GET" || watchPeer.Load() != r.RemoteAddr {
					http.Error(w, "not the original connection", 400)
					return
				}
				fmt.Fprint(w, "ok")
				return
			}
			q := r.URL.Query()
			if r.ProtoMajor != 2 || r.Method != "GET" || r.URL.Path != "/api/v1/namespaces/trial/configmaps" || q.Get("watch") != "true" || q.Get("resourceVersion") != prev || q.Get("fieldSelector") != "metadata.name=probe" {
				http.Error(w, "unexpected watch", 400)
				return
			}
			select {
			case requests <- site + ":" + prev:
				watchPeer.Store(r.RemoteAddr)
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
		first := dials.Add(1) == 1
		conn, err := (&net.Dialer{}).DialContext(ctx, network, addr)
		if err == nil && first && multiplex {
			return idleConn{conn, &expired}, nil
		}
		return conn, err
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
			if !multiplex {
				close(release)
				home.CloseClientConnections()
				continue
			}
			start := time.Now()
			for time.Since(start) < 2*readIdle {
				time.Sleep(readIdle / 6)
				body, err := c.RESTClient().Get().AbsPath("/readyz").DoRaw(ctx)
				if err != nil || string(body) != "ok" {
					t.Fatalf("same-connection control failed: %v", err)
				}
			}
			if expired.Load() || dials.Load() != 1 {
				t.Fatal("connection changed during sibling stream traffic")
			}
			t.Log("watch remained silent for two idle intervals on the original connection")
		} else if multiplex && (!expired.Load() || dials.Load() != 2) {
			t.Fatal("watch did not recover via idle timeout and one new dial")
		}
	}
}
