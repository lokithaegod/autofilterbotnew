package index

import (
	"context"
	"fmt"
	"runtime/debug"

	"go.uber.org/zap"
	"sync"
)

// Manager allows for managing active index operations conveniently.
// Must be initialised using NewManager at app startup.
type Manager struct {
	mu         sync.Mutex
	operations map[string]*Operation
}

// NewManager intialises a new index manager.
func NewManager() *Manager {
	return &Manager{
		operations: make(map[string]*Operation),
	}
}

// GetOperation fetches the operation with corresponding pid.
func (m *Manager) GetOperation(pid string) (*Operation, bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	o, ok := m.operations[pid]
	return o, ok
}

// CancelOperation cancels the active operation and deletes from active operations map.
// NOTE: does not delete from database or set status to paused.
func (m *Manager) CancelOperation(pid string) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	o, ok := m.operations[pid]
	if !ok {
		return false
	}

	o.cancelFunc()
	delete(m.operations, pid)

	return true
}

// InsertOperation adds an operation to the actove operations map.
func (m *Manager) InsertOperation(o *Operation) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.operations[o.ID] = o
}

// RunOperation starts the index operation from the crrent message in the background.
func (m *Manager) RunOperation(ctx context.Context, o *Operation) {
	m.InsertOperation(o)
	go func() {
		defer func() {
			m.mu.Lock()
			defer m.mu.Unlock()
			if m.operations[o.ID] == o {
				delete(m.operations, o.ID)
			}
		}()
		defer func() {
			if recovered := recover(); recovered != nil {
				o.log.Error("index worker panic recovered", zap.String("pid", o.ID), zap.String("panic_type", fmt.Sprintf("%T", recovered)), zap.ByteString("stack", debug.Stack()))
				o.pauseAfterFailure("The indexing worker stopped unexpectedly. Resume to continue from its saved position.")
			}
		}()
		o.run(ctx)
	}()
}
