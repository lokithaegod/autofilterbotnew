package core

import (
	"context"
	"errors"
	"sync"
	"time"

	"github.com/amarnathcjd/gogram/telegram"
)

var errImportBusy = errors.New("account busy")
var errImportWait = errors.New("account waiting")

// One authenticated client for a long-running account transfer. Borrowers
// must drain before the transfer's deferred client.Stop can close the socket.
type importSession struct {
	mu     sync.Mutex
	ctx    context.Context
	client *telegram.Client
	owner  int64
	users  sync.WaitGroup
}

var sharedImports importSession

func (s *importSession) publish(parent context.Context, client *telegram.Client, owner int64) func() {
	ctx, cancel := context.WithCancel(parent)
	s.mu.Lock()
	s.ctx, s.client, s.owner = ctx, client, owner
	s.mu.Unlock()
	return func() {
		s.mu.Lock()
		s.client = nil
		cancel()
		s.mu.Unlock()
		s.users.Wait()
	}
}

type importWork func(context.Context, *telegram.Client, int64) error

func (s *importSession) borrow(parent context.Context, work importWork) (bool, error) {
	s.mu.Lock()
	lifetime, client, owner := s.ctx, s.client, s.owner
	if client == nil || lifetime.Err() != nil {
		s.mu.Unlock()
		return false, nil
	}
	s.users.Add(1)
	s.mu.Unlock()
	defer s.users.Done()
	ctx, cancel := context.WithCancel(parent)
	defer cancel()
	stop := context.AfterFunc(lifetime, cancel)
	defer stop()
	if work == nil {
		return true, nil
	}
	return true, work(ctx, client, owner)
}

// Only hold the lane during an RPC, never while sleeping between posts
// or waiting for a provider to reply.
type accountLane struct {
	slot  chan struct{}
	until time.Time
}

var telegramLane = accountLane{slot: make(chan struct{}, 1)}

func laneCall[T any](ctx context.Context, l *accountLane, fn func() (T, error)) (T, error) {
	var zero T
	select {
	case <-ctx.Done():
		return zero, ctx.Err()
	case l.slot <- struct{}{}:
	}
	defer func() { <-l.slot }()
	if ctx.Err() != nil {
		return zero, ctx.Err()
	}
	if time.Now().Before(l.until) {
		return zero, errImportWait
	}
	result, err := fn()
	if d, ok := accountFloodDelay(err); ok {
		l.until = time.Now().Add(d + time.Millisecond)
	}
	return result, err
}
func (l *accountLane) deadline(ctx context.Context) time.Time {
	select {
	case <-ctx.Done():
		return time.Time{}
	case l.slot <- struct{}{}:
	}
	defer func() { <-l.slot }()
	return l.until
}
func runImportWork(ctx context.Context, client *telegram.Client, owner int64, work importWork) error {
	importOwner.Store(owner)
	if work == nil {
		return nil
	}
	err := work(ctx, client, owner)
	if wait, ok := accountFloodDelay(err); ok {
		save, stop := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
		defer stop()
		if e := _app.DB.SaveAccountForwardWait(save, owner, time.Now().Add(wait)); e != nil {
			return e
		}
	}
	return err
}
