package retrywatch

import (
	"context"
	"encoding/pem"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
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

// A fresh OS process has neither the previous store nor its handler sync state.
func TestInformerProcessRestart(t *testing.T) {
	if urlString := os.Getenv("FIXTURE_RESTART_CHILD_URL"); urlString != "" {
		restartChild(t, urlString)
		return
	}
	var requests atomic.Int32
	s := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		if r.ProtoMajor != 2 || r.Method != "GET" || r.URL.Path != "/api/v1/namespaces/trial/configmaps" || q.Get("watch") != "true" || q.Get("sendInitialEvents") != "true" || q.Get("resourceVersion") != "" {
			http.Error(w, "unexpected request", 400)
			return
		}
		requests.Add(1)
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprintln(w, `{"type":"ADDED","object":{"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":"trial","name":"probe","uid":"same-uid","resourceVersion":"unchanged"}}}`)
		fmt.Fprintln(w, `{"type":"BOOKMARK","object":{"apiVersion":"v1","kind":"ConfigMap","metadata":{"resourceVersion":"snapshot","annotations":{"k8s.io/initial-events-end":"true"}}}}`)
		w.(http.Flusher).Flush()
		<-r.Context().Done()
	}))
	s.EnableHTTP2 = true
	s.StartTLS()
	defer s.Close()
	ca := filepath.Join(t.TempDir(), "ca.pem")
	if err := os.WriteFile(ca, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: s.Certificate().Raw}), 0600); err != nil {
		t.Fatal(err)
	}
	for n := int32(1); n <= 2; n++ {
		ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
		cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestInformerProcessRestart$")
		cmd.Env = append(os.Environ(), "FIXTURE_RESTART_CHILD_URL="+s.URL, "FIXTURE_RESTART_CA="+ca)
		out, err := cmd.CombinedOutput()
		cancel()
		if err != nil || strings.Count(string(out), "initial trial/probe same-uid unchanged\n") != 1 || requests.Load() != n {
			t.Fatalf("run %d: %v: %s", n, err, out)
		}
	}
}

func restartChild(t *testing.T, server string) {
	u, e := url.Parse(server)
	if e != nil || u.Scheme != "https" || u.Hostname() != "127.0.0.1" {
		t.Fatal("loopback TLS required")
	}
	c, e := typed.NewForConfig(&rest.Config{Host: server, TLSClientConfig: rest.TLSClientConfig{CAFile: os.Getenv("FIXTURE_RESTART_CA")}, Proxy: func(*http.Request) (*url.URL, error) { return nil, nil }})
	if e != nil {
		t.Fatal(e)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	lw := &cache.ListWatch{WatchFuncWithContext: func(ctx context.Context, o metav1.ListOptions) (watch.Interface, error) {
		return c.ConfigMaps("trial").Watch(ctx, o)
	}, ListWithContextFunc: func(context.Context, metav1.ListOptions) (runtime.Object, error) {
		return nil, fmt.Errorf("unexpected LIST")
	}}
	inf := cache.NewSharedInformer(lw, &core.ConfigMap{}, 0)
	reg, e := inf.AddEventHandler(cache.ResourceEventHandlerDetailedFuncs{AddFunc: func(v interface{}, initial bool) {
		cm := v.(*core.ConfigMap)
		if !initial {
			t.Error("not initial")
		}
		fmt.Printf("initial %s/%s %s %s\n", cm.Namespace, cm.Name, cm.UID, cm.ResourceVersion)
	}, UpdateFunc: func(interface{}, interface{}) { t.Error("unexpected update") }, DeleteFunc: func(interface{}) { t.Error("unexpected delete") }})
	if e != nil {
		t.Fatal(e)
	}
	done := make(chan struct{})
	go func() { defer close(done); inf.RunWithContext(ctx) }()
	defer func() { cancel(); <-done }()
	if !cache.WaitForCacheSync(ctx.Done(), reg.HasSynced) {
		t.Fatal("handler not synced")
	}
}
