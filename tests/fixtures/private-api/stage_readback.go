// A loopback-only readback for the isolated namespace (no host resolver config).
package main

import (
	"context"
	"fmt"
	"net"
	"os"
	"strconv"
	"time"
)

func main() {
	if len(os.Args) != 3 {
		os.Exit(2)
	}
	p, e := strconv.ParseUint(os.Args[1], 10, 16)
	if e != nil || p < 1024 {
		os.Exit(2)
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	r := net.Resolver{PreferGo: true, Dial: func(ctx context.Context, network, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, network, fmt.Sprintf("127.0.0.1:%d", p))
	}}
	const name = "api.socrat.alchemmist.xyz."
	switch os.Args[2] {
	case "TXT":
		v, e := r.LookupTXT(ctx, name)
		if e != nil {
			os.Exit(1)
		}
		for _, s := range v {
			fmt.Printf("%q\n", s)
		}
	case "A":
		v, e := r.LookupIP(ctx, "ip4", name)
		if e != nil {
			os.Exit(1)
		}
		for _, ip := range v {
			fmt.Println(ip)
		}
	default:
		os.Exit(2)
	}
}
