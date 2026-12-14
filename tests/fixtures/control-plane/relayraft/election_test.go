package relayraft

import (
	"fmt"
	"slices"
	"testing"

	pb "go.etcd.io/raft/v3/raftpb"
)

func TestHandoffDoesNotPinLeader(t *testing.T) {
	for _, first := range []uint64{nl, moscow} {
		t.Run(fmt.Sprintf("delivered-prevote-%d", first), func(t *testing.T) {
			l := start(t, nl)
			l.voters[nl].TransferLeader(home)
			l.drain()
			if l.leader() != home {
				t.Fatal("handoff did not elect HOME")
			}
			l.commit("after-handoff")
			term := l.voters[home].BasicStatus().Term
			all := slices.Clone(l.online)
			l.online = []uint64{nl, moscow}
			l.dropMessage = func(m pb.Message) bool {
				return m.Type == pb.MsgPreVote && m.From != first
			}
			l.tick(5 * election)
			if l.leader() != first {
				t.Fatal("no election under prescribed delivery")
			}
			l.dropMessage = nil
			l.commit("survivors")
			if l.leader() != first || l.voters[first].BasicStatus().Term <= term {
				t.Fatal("expected first candidate to win a new term")
			}
			elected := l.voters[first].BasicStatus().Term
			l.online = all
			l.tick(10 * election)
			l.commit("after-return")
			if l.leader() != first {
				t.Fatal("returning member displaced elected leader")
			}
			expected := []string{"baseline", "after-handoff", "survivors", "after-return"}
			for _, v := range l.voters {
				if v.BasicStatus().Term != elected || v.BasicStatus().Lead != first || !slices.Equal(v.applied, expected) {
					t.Fatal("leadership or applied history did not converge")
				}
			}
		})
	}
}
