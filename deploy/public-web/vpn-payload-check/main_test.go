//go:build linux

package main

import (
	"golang.org/x/net/dns/dnsmessage"
	"testing"
)

func TestAnswer(t *testing.T) {
	s := dnsmessage.SOAResource{NS: dnsmessage.MustNewName("ns1.alchemmist.xyz."), MBox: dnsmessage.MustNewName("hostmaster.alchemmist.xyz."), Serial: 12}
	m := dnsmessage.Message{Header: dnsmessage.Header{ID: 5, Response: true, Authoritative: true}, Questions: []dnsmessage.Question{question}, Answers: []dnsmessage.Resource{{Header: dnsmessage.ResourceHeader{Name: question.Name, Class: question.Class}, Body: &s}}}
	for _, tc := range []struct {
		id         uint16
		aa, tc, ok bool
	}{{5, true, false, true}, {4, true, false, false}, {5, false, false, false}, {5, true, true, false}} {
		m.Authoritative = tc.aa
		m.Truncated = tc.tc
		b, e := m.Pack()
		if e != nil {
			t.Fatal(e)
		}
		_, e = check(b, tc.id)
		if (e == nil) != tc.ok {
			t.Fatal(tc)
		}
	}
}
