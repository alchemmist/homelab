package leasehandoff

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sync"
	"testing"
	"testing/synctest"
	"time"

	le "k8s.io/client-go/tools/leaderelection"
	rl "k8s.io/client-go/tools/leaderelection/resourcelock"
)

type budget struct{ lease, renew int }

var standard = budget{15, 10}
var extended = budget{30, 20}
var long = budget{45, 30}

type memoryLock struct {
	mu               sync.Mutex
	record           rl.LeaderElectionRecord
	blockedUntil     time.Time
	started, stopped time.Time
	writes           int
}

func (*memoryLock) Identity() string   { return "candidate" }
func (*memoryLock) Describe() string   { return "synthetic" }
func (*memoryLock) RecordEvent(string) {}
func (*memoryLock) Create(context.Context, rl.LeaderElectionRecord) error {
	return errors.New("record already exists")
}

func (l *memoryLock) wait(ctx context.Context) error {
	l.mu.Lock()
	delay := time.Until(l.blockedUntil)
	l.mu.Unlock()
	if delay > 0 {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(delay):
		}
	}
	return ctx.Err()
}

func (l *memoryLock) Get(ctx context.Context) (*rl.LeaderElectionRecord, []byte, error) {
	if err := l.wait(ctx); err != nil {
		return nil, nil, err
	}
	snapshot := l.record
	data, err := json.Marshal(snapshot)
	return &snapshot, data, err
}

func (l *memoryLock) Update(ctx context.Context, next rl.LeaderElectionRecord) error {
	if err := l.wait(ctx); err != nil {
		return err
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	l.record = next
	l.writes++
	return nil
}

func (l *memoryLock) run(t *testing.T, b budget) context.CancelFunc {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	elector, err := le.NewLeaderElector(le.LeaderElectionConfig{
		Lock:          l,
		LeaseDuration: time.Duration(b.lease) * time.Second,
		RenewDeadline: time.Duration(b.renew) * time.Second,
		RetryPeriod:   2 * time.Second,
		Callbacks: le.LeaderCallbacks{
			OnStartedLeading: func(context.Context) { l.started = time.Now() },
			OnStoppedLeading: func() { l.stopped = time.Now() },
		},
	})
	if err != nil {
		cancel()
		t.Fatal(err)
	}
	go elector.Run(ctx)
	synctest.Wait()
	return cancel
}

func TestRenewalStall(t *testing.T) {
	for _, b := range []budget{standard, extended, long} {
		for _, seconds := range []int{8, 11, 18, 24, 35} {
			t.Run(fmt.Sprintf("lease%d/stall%d", b.lease, seconds), func(t *testing.T) {
				synctest.Test(t, func(t *testing.T) {
					lock := new(memoryLock)
					cancel := lock.run(t, b)
					defer cancel()
					lock.mu.Lock()
					if lock.started.IsZero() || lock.writes == 0 || lock.record.LeaseDurationSeconds != b.lease {
						lock.mu.Unlock()
						t.Fatal("initial acquisition failed")
					}
					before := lock.writes
					lock.blockedUntil = time.Now().Add(time.Duration(2+seconds) * time.Second)
					lock.mu.Unlock()
					time.Sleep(time.Duration(seconds+5) * time.Second)
					synctest.Wait()
					lost := !lock.stopped.IsZero()
					if lost != (seconds > b.renew) || (lost && lock.writes != before) || (!lost && lock.writes <= before) {
						t.Fatalf("lost=%t writes=%d initial=%d", lost, lock.writes, before)
					}
				})
			})
		}
	}
}

func TestHandoffAfterSilentHolder(t *testing.T) {
	for _, old := range []budget{standard, extended, long} {
		for _, next := range []budget{standard, extended, long} {
			t.Run(fmt.Sprintf("lease%d/to%d", old.lease, next.lease), func(t *testing.T) {
				synctest.Test(t, func(t *testing.T) {
					lock := &memoryLock{record: rl.LeaderElectionRecord{HolderIdentity: "silent", LeaseDurationSeconds: old.lease}}
					start := time.Now()
					cancel := lock.run(t, next)
					defer cancel()
					expiry := time.Duration(old.lease) * time.Second
					time.Sleep(expiry + 5*time.Second)
					synctest.Wait()
					elapsed := lock.started.Sub(start)
					if elapsed < expiry || elapsed > expiry+5*time.Second || lock.record.HolderIdentity != "candidate" || lock.record.LeaseDurationSeconds != next.lease {
						t.Fatalf("unexpected handoff at %v", elapsed)
					}
				})
			})
		}
	}
}
