// Exercise the pure Go default resolver, without a custom Dial or resolver cache.
package main

import (
	"bufio"
	"context"
	"fmt"
	"net"
	"os"
	"time"
)

func main() {
	if len(os.Args) != 2 || (os.Args[1] != "ip4" && os.Args[1] != "host") {
		os.Exit(2)
	}
	in := bufio.NewScanner(os.Stdin)
	for in.Scan() {
		ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
		const name = "api.socrat.alchemmist.xyz."
		var ips []string
		var err error
		if os.Args[1] == "host" {
			ips, err = net.DefaultResolver.LookupHost(ctx, name)
		} else {
			var addrs []net.IP
			addrs, err = net.DefaultResolver.LookupIP(ctx, "ip4", name)
			for _, a := range addrs {
				ips = append(ips, a.String())
			}
		}
		cancel()
		if err != nil {
			fmt.Println("no-answer")
		} else if len(ips) == 1 {
			fmt.Println(ips[0])
		} else {
			os.Exit(3)
		}
	}
	if in.Err() != nil {
		os.Exit(4)
	}
}
