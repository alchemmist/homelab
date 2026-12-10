// Fixture: hostname-verified HTTPS against namespace-local synthetic responders only.
package main

import (
	"bufio"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptrace"
	"os"
	"sync/atomic"
	"time"
)

const host = "api.socrat.alchemmist.xyz"

func main() {
	if len(os.Args) == 5 && os.Args[1] == "serve" {
		site := os.Args[2]
		ip, ok := map[string]string{"home": "10.250.0.1", "moscow": "10.250.0.40"}[site]
		if !ok {
			panic("region")
		}
		s := http.Server{Addr: ip + ":16443", ReadHeaderTimeout: 2 * time.Second, Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.Method == "GET" && r.URL.Path == "/fixture-watch" {
				w.Header().Set("Content-Type", "application/json")
				fmt.Fprintln(w, site)
				w.(http.Flusher).Flush()
				<-r.Context().Done()
				return
			}
			if r.Method != "GET" || r.URL.Path != "/readyz" {
				http.NotFound(w, r)
				return
			}
			fmt.Fprint(w, site)
		})}
		panic(s.ListenAndServeTLS(os.Args[3], os.Args[4]))
	}
	if len(os.Args) != 3 || (os.Args[1] != "h1" && os.Args[1] != "h2") {
		os.Exit(2)
	}
	pem, e := os.ReadFile(os.Args[2])
	if e != nil {
		panic(e)
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(pem) {
		panic("ca")
	}
	tr := &http.Transport{TLSClientConfig: &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS12}, ForceAttemptHTTP2: os.Args[1] == "h2"}
	defer func() { tr.CloseIdleConnections() }()
	client := http.Client{Transport: tr, Timeout: 4 * time.Second}
	in := bufio.NewScanner(os.Stdin)
	var cancelWatch context.CancelFunc
	var watchBody io.ReadCloser
	for in.Scan() {
		if in.Text() == "watch" {
			if watchBody != nil {
				panic("watch already open")
			}
			ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
			cancelWatch = cancel
			req, err := http.NewRequestWithContext(ctx, "GET", "https://"+host+":16443/fixture-watch", nil)
			if err != nil {
				panic(err)
			}
			wc := http.Client{Transport: tr}
			res, err := wc.Do(req)
			if err != nil {
				panic(err)
			}
			if res.ProtoMajor != 2 || res.StatusCode != 200 || len(res.TLS.VerifiedChains) == 0 {
				panic("watch transport")
			}
			watchBody = res.Body
			line, err := bufio.NewReader(watchBody).ReadString('\n')
			if err != nil {
				panic(err)
			}
			fmt.Print("watch " + line)
			continue
		}
		if in.Text() == "cancel-watch" {
			if watchBody == nil {
				panic("no watch")
			}
			cancelWatch()
			watchBody.Close()
			watchBody = nil
			fmt.Println("watch canceled")
			continue
		}

		if in.Text() == "new-pool" {
			if watchBody != nil {
				panic("watch still active")
			}
			old := tr
			tr = old.Clone()
			client.Transport = tr
			old.CloseIdleConnections()
			fmt.Println("new pool")
			continue
		}
		if in.Text() == "close-idle" {
			tr.CloseIdleConnections()
			fmt.Println("closed-idle")
			continue
		}
		if in.Text() != "get" {
			os.Exit(5)
		}
		var dns, handshake atomic.Int32
		var reused atomic.Bool
		trace := httptrace.ClientTrace{DNSStart: func(httptrace.DNSStartInfo) { dns.Add(1) }, TLSHandshakeStart: func() { handshake.Add(1) }, GotConn: func(c httptrace.GotConnInfo) { reused.Store(c.Reused) }}
		req, e := http.NewRequestWithContext(httptrace.WithClientTrace(context.Background(), &trace), "GET", "https://"+host+":16443/readyz", nil)
		if e != nil {
			panic(e)
		}
		resp, e := client.Do(req)
		if e != nil {
			if errors.Is(e, context.DeadlineExceeded) {
				if err := json.NewEncoder(os.Stdout).Encode(map[string]any{"error": "deadline", "reused": reused.Load(), "dns": dns.Load(), "tls": handshake.Load()}); err != nil {
					panic(err)
				}
				continue
			}
			panic(e)
		}
		b, e := io.ReadAll(io.LimitReader(resp.Body, 32))
		resp.Body.Close()
		if e != nil || resp.StatusCode != 200 || len(resp.TLS.VerifiedChains) == 0 {
			panic("invalid reply")
		}
		if e = json.NewEncoder(os.Stdout).Encode(map[string]any{"site": string(b), "proto": resp.ProtoMajor, "reused": reused.Load(), "dns": dns.Load(), "tls": handshake.Load()}); e != nil {
			panic(e)
		}
	}
}
