// Run only in a disposable Linux network namespace with the two loopback
// nameservers specified below. No production names or notification traffic.
package main

import (
	"encoding/binary"
	"fmt"
	"net"
	"os"
	"strings"
	"time"
)

func responder(address string, target byte) *net.UDPConn {
	c, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.ParseIP(address), Port: 53})
	if err != nil {
		panic(err)
	}
	go func() {
		for {
			var packet [512]byte
			n, peer, e := c.ReadFromUDP(packet[:])
			if e != nil {
				return
			}
			if n < 17 {
				continue
			}
			i := 12
			var labels []string
			for i < n && packet[i] != 0 {
				sz := int(packet[i])
				i++
				if sz > 63 || i+sz >= n {
					return
				}
				labels = append(labels, string(packet[i:i+sz]))
				i += sz
			}
			if i+5 > n {
				continue
			}
			reply := append([]byte(nil), packet[:i+5]...)
			binary.BigEndian.PutUint16(reply[2:4], 0x8180)
			binary.BigEndian.PutUint16(reply[6:8], 1)
			binary.BigEndian.PutUint16(reply[10:12], 0)
			if binary.BigEndian.Uint16(packet[i+1:i+3]) != 1 {
				binary.BigEndian.PutUint16(reply[6:8], 0)
				_, _ = c.WriteToUDP(reply, peer)
				continue
			}
			ip := byte(12)
			if strings.Join(labels, ".") == "notify.example.test" {
				ip = target
			}
			reply = append(reply, 192, 12, 0, 1, 0, 1, 0, 0, 0, 0, 0, 4, 127, 0, 0, ip)
			_, _ = c.WriteToUDP(reply, peer)
		}
	}()
	return c
}
func check(name, want string) {
	ips, e := net.LookupIP(name + ".")
	if e != nil {
		panic(e)
	}
	for _, ip := range ips {
		if ip.String() == want {
			return
		}
	}
	panic("unexpected DNS answer")
}
func main() {
	conf, e := os.ReadFile("/etc/resolv.conf")
	if e != nil || string(conf) != "nameserver 127.0.0.1\nnameserver 127.0.0.2\noptions timeout:1 attempts:1\n" {
		panic("isolated resolver configuration required")
	}
	primary := responder("127.0.0.1", 10)
	backup := responder("127.0.0.2", 11)
	defer backup.Close()
	check("notify.example.test", "127.0.0.10")
	check("other.example.test", "127.0.0.12")
	c, e := net.DialTimeout("tcp4", "notify.example.test.:443", time.Second*2)
	if e == nil {
		c.Close()
		panic("unexpected listener")
	}
	check("notify.example.test", "127.0.0.10")
	primary.Close()
	check("notify.example.test", "127.0.0.11")
	check("other.example.test", "127.0.0.12")
	primary = responder("127.0.0.1", 10)
	defer primary.Close()
	check("notify.example.test", "127.0.0.10")
	fmt.Println("primary healthy; refused endpoint did not switch DNS; secondary used on resolver loss; primary restored")
}
