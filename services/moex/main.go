package main

import (
	"crypto/tls"
	"crypto/x509"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"regexp"
	"strings"
	"sync"
	"time"
)

const symbols = "TMOS SBGB SBRB SBCB TGLD TMON SBMX SBGD SBMM EQMX OBLG GOLD LQDT"

var boardID = regexp.MustCompile(`^[A-Z0-9]{4}$`)
var decimal = regexp.MustCompile(`^[0-9]{1,14}(\.[0-9]{1,12})?$`)
var msk = time.FixedZone("MSK", 10800)

type row struct {
	Attributes []xml.Attr `xml:",any,attr"`
}

func (r row) get(key string) string {
	for _, a := range r.Attributes {
		if strings.EqualFold(a.Name.Local, key) {
			return a.Value
		}
	}
	return ""
}

type document struct {
	Tables []struct {
		ID   string `xml:"id,attr"`
		Rows []row  `xml:"rows>row"`
	} `xml:"data"`
}

func (d document) rows(id string) []row {
	for _, t := range d.Tables {
		if t.ID == id {
			return t.Rows
		}
	}
	return nil
}

func client() *http.Client {
	pem, err := os.ReadFile("root.pem")
	if err != nil {
		log.Fatal(err)
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(pem) {
		log.Fatal("invalid ISS CA")
	}
	return &http.Client{Timeout: 4 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }, Transport: &http.Transport{TLSClientConfig: &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS12}, MaxConnsPerHost: 4, IdleConnTimeout: 30 * time.Second}}
}

func readISS(c *http.Client, path string) (document, error) {
	var d document
	res, err := c.Get("https://iss.moex.com/iss/" + path)
	if err != nil {
		return d, err
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return d, fmt.Errorf("ISS status %d", res.StatusCode)
	}
	data, err := io.ReadAll(io.LimitReader(res.Body, 512*1024+1))
	if err != nil || len(data) > 512*1024 {
		return d, errors.New("ISS response incomplete or oversized")
	}
	err = xml.Unmarshal(data, &d)
	return d, err
}

type quote struct {
	XMLName  xml.Name `xml:"quote"`
	Ticker   string   `xml:"ticker,attr"`
	Board    string   `xml:"board,attr"`
	Name     string   `xml:"name,attr"`
	Price    string   `xml:"price,attr"`
	Currency string   `xml:"currency,attr"`
	Kind     string   `xml:"price_kind,attr"`
	Date     string   `xml:"quote_date,attr"`
	Time     string   `xml:"quote_time,attr,omitempty"`
	Fetched  string   `xml:"fetched_at,attr"`
}

func rub(s string) bool { return s == "RUB" || s == "SUR" }

func fetch(c *http.Client, ticker string) ([]byte, error) {
	boards, err := readISS(c, "securities/"+ticker+".xml?iss.meta=off&iss.only=boards")
	if err != nil {
		return nil, err
	}
	board := ""
	for _, r := range boards.rows("boards") {
		if r.get("secid") == ticker && r.get("engine") == "stock" && r.get("market") == "shares" && r.get("is_primary") == "1" && r.get("is_traded") == "1" {
			if board != "" || !rub(r.get("currencyid")) || !boardID.MatchString(r.get("boardid")) {
				return nil, errors.New("ambiguous or unsupported board")
			}
			board = r.get("boardid")
		}
	}
	if board == "" {
		return nil, errors.New("no primary board")
	}
	data, err := readISS(c, "engines/stock/markets/shares/boards/"+board+"/securities/"+ticker+".xml?iss.meta=off&iss.only=securities,marketdata")
	if err != nil {
		return nil, err
	}
	s, m := data.rows("securities"), data.rows("marketdata")
	if len(s) != 1 || len(m) != 1 {
		return nil, errors.New("missing or ambiguous quote")
	}
	for _, r := range []row{s[0], m[0]} {
		if r.get("secid") != ticker || r.get("boardid") != board {
			return nil, errors.New("ISS identity mismatch")
		}
	}
	now := time.Now().In(msk)
	q := quote{Ticker: ticker, Board: board, Name: s[0].get("SECNAME"), Price: m[0].get("LAST"), Currency: "RUB", Kind: "last", Fetched: now.UTC().Format(time.RFC3339)}
	if !rub(s[0].get("CURRENCYID")) || strings.TrimSpace(q.Name) == "" {
		return nil, errors.New("invalid currency or name")
	}
	var at time.Time
	if q.Price == "" {
		q.Kind = "previous_close"
		q.Price = s[0].get("PREVLEGALCLOSEPRICE")
		q.Date = s[0].get("PREVDATE")
		at, err = time.ParseInLocation(time.DateOnly, q.Date, msk)
	} else {
		var system time.Time
		system, err = time.ParseInLocation(time.DateTime, m[0].get("SYSTIME"), msk)
		if err != nil {
			return nil, err
		}
		at, err = time.ParseInLocation(time.DateTime, system.Format(time.DateOnly)+" "+m[0].get("UPDATETIME"), msk)
		if at.After(system) {
			at = at.AddDate(0, 0, -1)
		}
		q.Date = at.Format(time.DateOnly)
		q.Time = at.Format(time.RFC3339)
	}
	if err != nil || at.After(now.Add(time.Minute)) || now.Sub(at) > 7*24*time.Hour || !decimal.MatchString(q.Price) || strings.Trim(q.Price, "0.") == "" {
		return nil, errors.New("invalid or stale quote")
	}
	return xml.Marshal(q)
}

type entry struct {
	sync.Mutex
	body  []byte
	until time.Time
}

func handler(c *http.Client) http.Handler {
	return newHandler(c, time.Now)
}

func newHandler(c *http.Client, clock func() time.Time) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(200) })
	for _, ticker := range strings.Fields(symbols) {
		e := new(entry)
		slots := make(chan struct{}, 8)
		mux.HandleFunc("GET /quotes/"+ticker+".xml", func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Cache-Control", "no-store")
			if r.URL.RawQuery != "" || r.ContentLength != 0 {
				http.Error(w, "unexpected input", 400)
				return
			}
			select {
			case slots <- struct{}{}:
				defer func() { <-slots }()
			default:
				http.Error(w, "busy", 503)
				return
			}
			e.Lock()
			if !clock().Before(e.until) {
				b, err := fetch(c, ticker)
				e.body = b
				e.until = clock().Add(5 * time.Minute)
				if err != nil {
					log.Printf("%s: %v", ticker, err)
					e.body = nil
					e.until = clock().Add(10 * time.Second)
				}
			}
			b := e.body
			e.Unlock()
			if b == nil {
				http.Error(w, "quote unavailable", 503)
				return
			}
			w.Header().Set("Content-Type", "application/xml; charset=utf-8")
			w.Write(b)
		})
	}
	return mux
}

func main() {
	s := http.Server{Addr: ":8080", Handler: handler(client()), ReadTimeout: 5 * time.Second, WriteTimeout: 12 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 8192}
	log.Fatal(s.ListenAndServe())
}
