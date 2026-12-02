package fsub

import (
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

const (
	downloadPromptLifetime = 15 * time.Minute
	getFilesLabel          = "Get Files"
)

type downloadPrompt struct {
	payload string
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
	missing, err := GetNotMemberOrRequest(bot, nil, channels, userID)
	if err != nil || len(missing) != 0 {
		return "", err
	}
	if !pendingDownloadPrompts.CompareAndDelete(userID, value) {
		return "", nil
	}
	return value.(*downloadPrompt).payload, nil
}
