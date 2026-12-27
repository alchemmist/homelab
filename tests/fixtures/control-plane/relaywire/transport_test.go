package relaywire

import (
	"bytes"
	"crypto/ecdh"
	"crypto/rand"
	"fmt"
	"net"
	"net/netip"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"golang.zx2c4.com/wireguard/conn"
	"golang.zx2c4.com/wireguard/conn/bindtest"
	"golang.zx2c4.com/wireguard/device"
	"golang.zx2c4.com/wireguard/tun/tuntest"
)

const (
	relay       bindtest.ChannelEndpoint = 1
	alternative bindtest.ChannelEndpoint = 2
)

type frame struct {
	path    bindtest.ChannelEndpoint
	payload []byte
}

type wire struct {
	inbox   chan frame
	other   *wire
	closed  chan struct{}
	once    sync.Once
	blocked [3]atomic.Bool
	dropped chan bindtest.ChannelEndpoint
	last    atomic.Uint32
}

func (w *wire) Open(uint16) ([]conn.ReceiveFunc, uint16, error) {
	w.closed = make(chan struct{})
	w.once = sync.Once{}
	return []conn.ReceiveFunc{w.receive}, 1, nil
}

func (w *wire) receive(packets [][]byte, sizes []int, eps []conn.Endpoint) (int, error) {
	select {
	case <-w.closed:
		return 0, net.ErrClosed
	case msg := <-w.inbox:
		sizes[0] = copy(packets[0], msg.payload)
		eps[0] = msg.path
		return 1, nil
	}
}

func (w *wire) Close() error {
	if w.closed != nil {
		w.once.Do(func() { close(w.closed) })
	}
	return nil
}
func (*wire) SetMark(uint32) error { return nil }
func (*wire) BatchSize() int       { return 1 }
func (*wire) ParseEndpoint(s string) (conn.Endpoint, error) {
	for _, path := range []bindtest.ChannelEndpoint{relay, alternative} {
		if s == path.DstToString() {
			return path, nil
		}
	}
	return nil, fmt.Errorf("not a fixture path")
}

func (w *wire) Send(packets [][]byte, ep conn.Endpoint) error {
	path := ep.(bindtest.ChannelEndpoint)
	w.last.Store(uint32(path))
	for _, packet := range packets {
		if w.blocked[path].Load() {
			select {
			case w.dropped <- path:
			default:
			}
			continue
		}
		select {
		case <-w.closed:
			return net.ErrClosed
		case w.other.inbox <- frame{path, bytes.Clone(packet)}:
		}
	}
	return nil
}

type endpoint struct {
	dev     *device.Device
	tun     *tuntest.ChannelTUN
	wire    *wire
	address netip.Addr
	peer    string
}

func (e *endpoint) selectPath(t *testing.T, path bindtest.ChannelEndpoint) {
	t.Helper()
	if err := e.dev.IpcSet(e.peer + "endpoint=" + path.DstToString() + "\n"); err != nil {
		t.Fatal("fixture endpoint rejected")
	}
}

func pair(t *testing.T) (*endpoint, *endpoint) {
	var peers [2]*endpoint
	var keys [2]*ecdh.PrivateKey
	for i := range peers {
		key, err := ecdh.X25519().GenerateKey(rand.Reader)
		if err != nil {
			t.Fatal("temporary key generation failed")
		}
		keys[i] = key
		peers[i] = &endpoint{
			wire:    &wire{inbox: make(chan frame, 32), dropped: make(chan bindtest.ChannelEndpoint, 32)},
			tun:     tuntest.NewChannelTUN(),
			address: netip.AddrFrom4([4]byte{192, 0, 2, byte(i + 1)}),
		}
	}
	for i, e := range peers {
		e.wire.other = peers[1-i].wire
		e.dev = device.NewDevice(e.tun.TUN(), e.wire, device.NewLogger(device.LogLevelSilent, ""))
		t.Cleanup(e.dev.Close)
		e.peer = fmt.Sprintf("public_key=%x\n", keys[1-i].PublicKey().Bytes())
		cfg := fmt.Sprintf("private_key=%x\n%sallowed_ip=%s/32\n", keys[i].Bytes(), e.peer, peers[1-i].address)
		if e.dev.IpcSet(cfg) != nil || e.dev.Up() != nil {
			t.Fatal("fixture initialization failed")
		}
	}
	peers[0].selectPath(t, relay)
	return peers[0], peers[1]
}

func (e *endpoint) send(t *testing.T, to *endpoint) []byte {
	t.Helper()
	packet := tuntest.Ping(to.address, e.address)
	select {
	case e.tun.Outbound <- packet:
	case <-time.After(2 * time.Second):
		t.Fatal("fixture transmit timeout")
	}
	return packet
}

func deliver(t *testing.T, from, to *endpoint, path bindtest.ChannelEndpoint) {
	t.Helper()
	want := from.send(t, to)
	select {
	case got := <-to.tun.Inbound:
		if !bytes.Equal(got, want) || from.wire.last.Load() != uint32(path) {
			t.Fatal("unexpected payload or path")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("no authenticated delivery")
	}
}

func lost(t *testing.T, from, to *endpoint, path bindtest.ChannelEndpoint) {
	t.Helper()
	from.send(t, to)
	select {
	case actual := <-from.wire.dropped:
		if actual != path {
			t.Fatal("unexpected loss path")
		}
	case <-to.tun.Inbound:
		t.Fatal("delivery across withdrawn path")
	case <-time.After(2 * time.Second):
		t.Fatal("no observed drop")
	}
}

func TestWarmRelayLoss(t *testing.T) {
	home, nl := pair(t)
	nl.selectPath(t, alternative)
	deliver(t, home, nl, relay)
	deliver(t, nl, home, relay)
	home.wire.blocked[relay].Store(true)
	nl.wire.blocked[relay].Store(true)
	lost(t, home, nl, relay)
	lost(t, nl, home, relay)
	nl.selectPath(t, alternative)
	deliver(t, nl, home, alternative)
	deliver(t, home, nl, alternative)
	home.wire.blocked[alternative].Store(true)
	deliver(t, nl, home, alternative)
	lost(t, home, nl, alternative)
	home.wire.blocked[alternative].Store(false)
	deliver(t, home, nl, alternative)
}

func TestColdRelayLoss(t *testing.T) {
	home, nl := pair(t)
	home.wire.blocked[relay].Store(true)
	nl.wire.blocked[relay].Store(true)
	lost(t, home, nl, relay)
}

func TestColdIndependentInitiator(t *testing.T) {
	home, nl := pair(t)
	home.wire.blocked[relay].Store(true)
	nl.wire.blocked[relay].Store(true)
	nl.selectPath(t, alternative)
	deliver(t, nl, home, alternative)
	deliver(t, home, nl, alternative)
}

func TestColdAlternativeMissingReturn(t *testing.T) {
	home, nl := pair(t)
	home.wire.blocked[relay].Store(true)
	nl.wire.blocked[relay].Store(true)
	home.wire.blocked[alternative].Store(true)
	nl.selectPath(t, alternative)
	nl.send(t, home)
	select {
	case path := <-home.wire.dropped:
		if path != alternative {
			t.Fatal("reply used an unexpected path")
		}
	case <-home.tun.Inbound:
		t.Fatal("delivery before handshake completion")
	case <-time.After(2 * time.Second):
		t.Fatal("no handshake reply observed")
	}
}
