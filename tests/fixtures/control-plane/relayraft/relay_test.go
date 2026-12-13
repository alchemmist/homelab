package relayraft

import (
	"errors"
	"fmt"
	"io"
	"log"
	"slices"
	"testing"

	"go.etcd.io/raft/v3"
	pb "go.etcd.io/raft/v3/raftpb"
)

const (
	home     uint64 = 1
	nl       uint64 = 2
	moscow   uint64 = 4
	election        = 10
)

type voter struct {
	*raft.RawNode
	disk    *raft.MemoryStorage
	applied []string
}

type lab struct {
	t           *testing.T
	voters      map[uint64]*voter
	online      []uint64
	dropMessage func(pb.Message) bool
}

func (l *lab) check(err error) {
	l.t.Helper()
	if err != nil {
		l.t.Fatal(err)
	}
}

func start(t *testing.T, initial uint64) *lab {
	l := &lab{t: t, voters: make(map[uint64]*voter), online: []uint64{home, nl, moscow}}
	peers := []raft.Peer{{ID: home}, {ID: nl}, {ID: moscow}}
	for _, id := range l.online {
		disk := raft.NewMemoryStorage()
		node, err := raft.NewRawNode(&raft.Config{
			ID: id, Storage: disk, ElectionTick: election, HeartbeatTick: 1,
			MaxSizePerMsg: 4096, MaxInflightMsgs: 16, CheckQuorum: true, PreVote: true,
			Logger: &raft.DefaultLogger{Logger: log.New(io.Discard, "", 0)},
		})
		l.check(err)
		l.check(node.Bootstrap(peers))
		l.voters[id] = &voter{RawNode: node, disk: disk}
	}
	l.drain()
	l.check(l.voters[initial].Campaign())
	l.drain()
	if l.leader() != initial {
		t.Fatal("initial campaign failed")
	}
	l.commit("baseline")
	return l
}

func (l *lab) drain() {
	for round := 0; round < 100; round++ {
		var queue []pb.Message
		idle := true
		for _, id := range l.online {
			v := l.voters[id]
			if !v.HasReady() {
				continue
			}
			idle = false
			r := v.Ready()
			if !raft.IsEmptySnap(r.Snapshot) {
				l.t.Fatal("unexpected snapshot")
			}
			l.check(v.disk.Append(r.Entries))
			if !raft.IsEmptyHardState(r.HardState) {
				l.check(v.disk.SetHardState(r.HardState))
			}
			for _, e := range r.CommittedEntries {
				switch e.Type {
				case pb.EntryConfChange:
					var cc pb.ConfChange
					l.check(cc.Unmarshal(e.Data))
					v.ApplyConfChange(cc)
				case pb.EntryNormal:
					if len(e.Data) > 0 {
						v.applied = append(v.applied, string(e.Data))
					}
				default:
					l.t.Fatal("unexpected membership operation")
				}
			}
			queue = append(queue, r.Messages...)
			v.Advance(r)
		}
		if idle {
			return
		}
		for _, m := range queue {
			if !slices.Contains(l.online, m.To) || (l.dropMessage != nil && l.dropMessage(m)) {
				continue
			}
			l.check(l.voters[m.To].Step(m))
		}
	}
	l.t.Fatal("message pump did not converge")
}

func (l *lab) tick(n int) {
	for range n {
		for _, id := range l.online {
			l.voters[id].Tick()
		}
		l.drain()
	}
}

func (l *lab) leader() uint64 {
	var leader uint64
	for _, id := range l.online {
		if l.voters[id].BasicStatus().RaftState == raft.StateLeader {
			if leader != 0 {
				l.t.Fatal("multiple active leaders")
			}
			leader = id
		}
	}
	return leader
}

func (l *lab) commit(key string) {
	l.t.Helper()
	for range 100 * election {
		if l.leader() != 0 {
			break
		}
		l.tick(1)
	}
	id := l.leader()
	if id == 0 {
		l.t.Fatalf("no leader for %s", key)
	}
	l.check(l.voters[id].Propose([]byte(key)))
	l.drain()
	for remaining := election; remaining > 0; remaining-- {
		if !slices.ContainsFunc(l.online, func(id uint64) bool {
			return !slices.Contains(l.voters[id].applied, key)
		}) {
			break
		}
		l.tick(1)
	}
	for _, member := range l.online {
		v := l.voters[member]
		if !slices.Contains(v.applied, key) {
			l.t.Fatalf("%s not applied on %d", key, member)
		}
		if len(v.Status().Config.Voters[0]) != 3 {
			l.t.Fatal("membership changed")
		}
	}
}

func TestRelayDependency(t *testing.T) {
	for _, initial := range []uint64{home, nl, moscow} {
		for _, fault := range []string{"process-only", "host-and-relay", "home-to-nl", "nl-to-home"} {
			t.Run(fmt.Sprintf("initial-%d/%s", initial, fault), func(t *testing.T) {
				l := start(t, initial)
				baseline := l.voters[home].BasicStatus().Commit
				l.online = []uint64{home, nl}
				if fault == "process-only" {
					l.tick(4 * election)
					l.commit("relay-preserved")
					return
				}
				l.dropMessage = func(m pb.Message) bool {
					from, to := m.From, m.To
					switch fault {
					case "home-to-nl":
						return from == home && to == nl
					case "nl-to-home":
						return from == nl && to == home
					case "host-and-relay":
						return true
					default:
						t.Fatalf("unknown fault %q", fault)
						return false
					}
				}
				for _, id := range l.online {
					err := l.voters[id].Propose([]byte("uncertain"))
					if err != nil && !errors.Is(err, raft.ErrProposalDropped) {
						l.check(err)
					}
				}
				l.drain()
				l.tick(10 * election)
				for _, id := range l.online {
					if l.voters[id].BasicStatus().Commit != baseline {
						t.Fatal("commit index moved without a majority")
					}
					if !slices.Equal(l.voters[id].applied, []string{"baseline"}) {
						t.Fatal("applied during partition")
					}
				}
				if l.leader() != 0 {
					t.Fatal("leader retained without quorum")
				}
				l.dropMessage = nil
				l.commit("transport-restored")
				if !slices.Equal(l.voters[home].applied, l.voters[nl].applied) {
					t.Fatal("divergent recovery")
				}
			})
		}
	}
}

func TestSurvivingPairAndCatchup(t *testing.T) {
	for _, paused := range []uint64{home, nl} {
		for _, initial := range []uint64{home, nl, moscow} {
			t.Run(fmt.Sprintf("pause-%d/initial-%d", paused, initial), func(t *testing.T) {
				l := start(t, initial)
				all := slices.Clone(l.online)
				l.online = slices.DeleteFunc(l.online, func(id uint64) bool { return id == paused })
				l.tick(10 * election)
				l.commit("survivors")
				if !slices.Equal(l.voters[paused].applied, []string{"baseline"}) {
					t.Fatal("paused member advanced")
				}
				l.online = all
				l.tick(10 * election)
				l.commit("rejoined")
				for _, id := range all {
					if !slices.Equal(l.voters[id].applied, []string{"baseline", "survivors", "rejoined"}) {
						t.Fatal("incomplete catchup")
					}
				}
			})
		}
	}
}
