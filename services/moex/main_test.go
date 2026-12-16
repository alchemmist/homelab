package main

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type transport func(*http.Request) (*http.Response, error)

func (f transport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func request(h http.Handler, path string) *httptest.ResponseRecorder {
	w := httptest.NewRecorder()
	h.ServeHTTP(w, httptest.NewRequest("GET", path, nil))
	return w
}

func TestQuotes(t *testing.T) {
	for _, tc := range []struct {
		board, last, currency string
		status                int
		want                  string
	}{
		{"TQTF", "12.2", "SUR", 200, `price="12.2"`},
		{"TQBR", "", "RUB", 200, `price_kind="previous_close"`},
		{"TQBR", "0", "SUR", 503, "unavailable"},
		{"TQBR", "1", "USD", 503, "unavailable"},
		{"TQBR", "NaN", "SUR", 503, "unavailable"},
		{"../x", "1", "SUR", 503, "unavailable"},
	} {
		now := time.Now().In(msk)
		var calls atomic.Int32
		clock := now
		h := newHandler(&http.Client{Transport: transport(func(r *http.Request) (*http.Response, error) {
			n := calls.Add(1)
			if n > 4 {
				return nil, io.EOF
			}
			body := fmt.Sprintf(`<document><data id="boards"><rows><row secid="TMOS" boardid="%s" engine="stock" market="shares" is_primary="1" is_traded="1" currencyid="RUB"/></rows></data></document>`, tc.board)
			if strings.Contains(r.URL.Path, "/engines/") {
				if !strings.Contains(r.URL.Path, "/boards/"+tc.board+"/securities/TMOS.xml") {
					t.Error(r.URL)
				}
				last := tc.last
				if n == 4 {
					last = "14.75"
				}
				body = fmt.Sprintf(`<document><data id="securities"><rows><row SECID="TMOS" BOARDID="%s" SECNAME="Fund" CURRENCYID="%s" PREVLEGALCLOSEPRICE="8" PREVDATE="%s"/></rows></data><data id="marketdata"><rows><row SECID="TMOS" BOARDID="%s" LAST="%s" SYSTIME="%s" UPDATETIME="%s"/></rows></data></document>`, tc.board, tc.currency, now.Add(-24*time.Hour).Format(time.DateOnly), tc.board, last, now.Format(time.DateTime), now.Format(time.TimeOnly))
			}
			return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(body))}, nil
		})}, func() time.Time { return clock })
		if request(h, "/quotes/BAD.xml").Code != 404 || calls.Load() != 0 {
			t.Fatal("invalid ticker")
		}
		done := make(chan bool)
		for range 8 {
			go func() {
				w := request(h, "/quotes/TMOS.xml")
				done <- w.Code == tc.status && strings.Contains(w.Body.String(), tc.want)
			}()
		}
		for range 8 {
			if !<-done {
				t.Error(tc)
			}
		}
		if calls.Load() > 2 {
			t.Error("duplicate fetch")
		}
		if tc.status == 200 {
			clock = clock.Add(5 * time.Minute)
			if w := request(h, "/quotes/TMOS.xml"); w.Code != 200 || !strings.Contains(w.Body.String(), `price="14.75"`) || calls.Load() != 4 {
				t.Fatal("expected refreshed quote")
			}
			clock = clock.Add(5 * time.Minute)
			if w := request(h, "/quotes/TMOS.xml"); w.Code != 503 || strings.Contains(w.Body.String(), "price=") {
				t.Fatal("served stale price")
			}
		}
	}
}

func TestLive(t *testing.T) {
	if os.Getenv("MOEX_LIVE") != "1" {
		t.Skip()
	}
	h := handler(client())
	for _, s := range strings.Fields(symbols) {
		w := request(h, "/quotes/"+s+".xml")
		if w.Code != 200 {
			t.Error(s, w.Code)
		}
		t.Log(w.Body.String())
	}
}

func TestHotTickerIsolation(t *testing.T) {
	started := make(chan struct{})
	release := make(chan struct{})
	defer close(release)
	h := handler(&http.Client{Transport: transport(func(r *http.Request) (*http.Response, error) {
		if strings.Contains(r.URL.Path, "TMOS") {
			close(started)
			<-release
		}
		return nil, io.EOF
	})})
	for range 40 {
		go request(h, "/quotes/TMOS.xml")
	}
	<-started
	if w := request(h, "/quotes/GOLD.xml"); w.Body.String() != "quote unavailable\n" {
		t.Fatal(w.Body.String())
	}
}
