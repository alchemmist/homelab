//go:build linux

// A payload-only witness: no credentials, peer management, route writes, or DNS fallback.
package main

import (
	"context"
	"crypto/rand"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"syscall"
	"time"

	"golang.org/x/net/dns/dnsmessage"
)

var invalid = errors.New("invalid SOA evidence")
var question = dnsmessage.Question{Name: dnsmessage.MustNewName("alchemmist.xyz."), Type: dnsmessage.TypeSOA, Class: dnsmessage.ClassINET}

func check(reply []byte, id uint16) (uint32, error) {
	var m dnsmessage.Message
	if m.Unpack(reply) != nil || m.ID != id || !m.Response || !m.Authoritative || m.Truncated || m.OpCode != 0 || m.RCode != dnsmessage.RCodeSuccess || len(m.Questions) != 1 || m.Questions[0] != question || len(m.Answers) != 1 {
		return 0, invalid
	}
	a := m.Answers[0]
	soa, ok := a.Body.(*dnsmessage.SOAResource)
	if !ok || a.Header.Name != question.Name || a.Header.Class != question.Class || soa.NS.String() != "ns1.alchemmist.xyz." || soa.MBox.String() != "hostmaster.alchemmist.xyz." || soa.Serial == 0 {
		return 0, invalid
	}
	return soa.Serial, nil
}

func sample(iface, network string) (uint32, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	d := net.Dialer{Control: func(_, _ string, raw syscall.RawConn) error {
		var err error
		if e := raw.Control(func(fd uintptr) {
			err = syscall.SetsockoptString(int(fd), syscall.SOL_SOCKET, syscall.SO_BINDTODEVICE, iface)
		}); e != nil {
			return e
		}
		return err
	}}
	c, e := d.DialContext(ctx, network, "109.173.40.247:53")
	if e != nil {
		return 0, e
	}
	defer c.Close()
	deadline, _ := ctx.Deadline()
	if e = c.SetDeadline(deadline); e != nil {
		return 0, e
	}
	var nonce [2]byte
	if _, e = rand.Read(nonce[:]); e != nil {
		return 0, e
	}
	id := binary.BigEndian.Uint16(nonce[:])
	m := dnsmessage.Message{Header: dnsmessage.Header{ID: id}, Questions: []dnsmessage.Question{question}}
	q, e := m.Pack()
	if e != nil {
		return 0, e
	}
	buf := make([]byte, 4097)
	if network == "tcp4" {
		q = append(binary.BigEndian.AppendUint16(nil, uint16(len(q))), q...)
	}
	n, e := c.Write(q)
	if e != nil || n != len(q) {
		return 0, invalid
	}
	if network == "tcp4" {
		var prefix [2]byte
		if _, e = io.ReadFull(c, prefix[:]); e != nil {
			return 0, e
		}
		n = int(binary.BigEndian.Uint16(prefix[:]))
		if n > 4096 {
			return 0, invalid
		}
		_, e = io.ReadFull(c, buf[:n])
	} else {
		n, e = c.Read(buf)
	}
	if e != nil || n > 4096 {
		return 0, invalid
	}
	return check(buf[:n], id)
}
func main() {
	if len(os.Args) != 2 || (os.Args[1] != "wg-proof" && os.Args[1] != "awg-proof") {
		fmt.Fprintln(os.Stderr, "select wg-proof or awg-proof in the isolated witness namespace")
		os.Exit(2)
	}
	pass := true
	for _, p := range []string{"udp4", "tcp4"} {
		serial, e := sample(os.Args[1], p)
		if e != nil {
			fmt.Println(p, "not-verified")
			pass = false
		} else {
			fmt.Println(p, "authoritative-soa", serial)
		}
	}
	if !pass {
		os.Exit(1)
	}
}
