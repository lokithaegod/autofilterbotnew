package core

import (
	"context"
	"fmt"
	"github.com/amarnathcjd/gogram/telegram"
	"strings"
	"time"
)

// ProSearch edits a menu in place or replies with a replacement. Callback
// bytes often refer to a row position and are only unique within one page.
type moviePages struct {
	visited map[string]bool
	picks   []choice
	next    []byte
	pending bool
	count   int
}

func (pages *moviePages) accept(p *importPlan, kb *telegram.ReplyInlineMarkup) bool {
	if pages.count > 0 && !pages.pending {
		return false
	}
	var signature strings.Builder
	for _, row := range kb.Rows {
		if row == nil {
			continue
		}
		for _, raw := range row.Buttons {
			b, ok := raw.(*telegram.KeyboardButtonCallback)
			if !ok || b == nil || b.RequiresPassword || len(b.Data) == 0 || len(b.Data) > 64 {
				continue
			}
			if sizeLabel.MatchString(b.Text) || nextLabel.MatchString(b.Text) {
				fmt.Fprintf(&signature, "%q:%x;", b.Text, b.Data)
			}
		}
	}
	key := signature.String()
	if key == "" || pages.visited[key] {
		return false
	}
	if pages.visited == nil {
		pages.visited = map[string]bool{}
	}
	pages.visited[key] = true
	pages.count++
	pages.picks, pages.next = p.buttons(kb, false, pages.count)
	pages.pending = false
	return true
}

func (pages *moviePages) action() []byte {
	if pages.pending {
		return nil
	}
	if len(pages.picks) > 0 {
		data := pages.picks[0].data
		pages.picks = pages.picks[1:]
		return data
	}
	pages.pending = pages.next != nil
	return pages.next
}

// A shared forwarding wait can begin mid-page. Wait without holding the lane.
// Only retry when the lane refused to start the call, never after a send.
func scanCall[T any](ctx context.Context, fn func() (T, error)) (T, error) {
	for {
		started := false
		v, e := laneCall(ctx, &telegramLane, func() (T, error) { started = true; return fn() })
		if started || e != errImportWait {
			return v, e
		}
		if e = pauseImport(ctx, time.Until(telegramLane.deadline(ctx))); e != nil {
			return v, e
		}
	}
}
