package fsub

import (
	"sync"
	"sync/atomic"
	"time"

	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

const (
	downloadPromptLifetime = 15 * time.Minute
	getFilesLabel          = "Get Files"
)

type downloadPrompt struct {
	payload    string
	rechecking atomic.Bool
}

var pendingDownloadPrompts sync.Map

func rememberDownloadPrompt(userID int64, payload string) {
	prompt := &downloadPrompt{payload: payload}
	pendingDownloadPrompts.Store(userID, prompt)
	time.AfterFunc(downloadPromptLifetime, func() {
		pendingDownloadPrompts.CompareAndDelete(userID, prompt)
	})
}

// TakeVerifiedDownload claims the latest pending request after a live check.
func TakeVerifiedDownload(bot *gotgbot.Bot, channels []model.Channel, userID int64) (string, error) {
	value, ok := pendingDownloadPrompts.Load(userID)
	if !ok {
		return "", nil
	}
	missing, err := missingChannels(bot, channels, userID)
	if err != nil || len(missing) != 0 {
		return "", err
	}
	if !pendingDownloadPrompts.CompareAndDelete(userID, value) {
		return "", nil
	}
	return value.(*downloadPrompt).payload, nil
}

// RecheckPendingDownload gives Telegram time to reflect a recent join.
// An expired, replaced, or delivered request stops the scheduled checks.
func RecheckPendingDownload(userID int64, check func()) {
	value, exists := pendingDownloadPrompts.Load(userID)
	if !exists || !value.(*downloadPrompt).rechecking.CompareAndSwap(false, true) {
		return
	}
	go func() {
		defer value.(*downloadPrompt).rechecking.Store(false)
		for _, delay := range []time.Duration{2 * time.Second, 4 * time.Second, 8 * time.Second} {
			time.Sleep(delay)
			if current, _ := pendingDownloadPrompts.Load(userID); current != value {
				return
			}
			check()
		}
	}()
}
