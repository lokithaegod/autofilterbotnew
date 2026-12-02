package fsub

import (
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/button"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

const (
	downloadPromptLifetime = 15 * time.Minute
	getFilesLabel          = "Get Files"
)

type downloadPrompt struct {
	messageID int64
	action    gotgbot.InlineKeyboardButton
}

var pendingDownloadPrompts sync.Map

func rememberDownloadPrompt(userID, messageID int64, action gotgbot.InlineKeyboardButton) {
	prompt := &downloadPrompt{messageID: messageID, action: action}
	pendingDownloadPrompts.Store(userID, prompt)
	time.AfterFunc(downloadPromptLifetime, func() {
		pendingDownloadPrompts.CompareAndDelete(userID, prompt)
	})
}

// RefreshDownloadPrompt updates the latest private prompt once all channels
// verify membership. The original action still checks membership at delivery.
func RefreshDownloadPrompt(bot *gotgbot.Bot, channels []model.Channel, userID int64) error {
	value, ok := pendingDownloadPrompts.Load(userID)
	if !ok {
		return nil
	}
	missing, err := GetNotMemberOrRequest(bot, nil, channels, userID)
	if err != nil || len(missing) != 0 {
		return err
	}
	if !pendingDownloadPrompts.CompareAndDelete(userID, value) {
		return nil
	}
	prompt := value.(*downloadPrompt)
	action := prompt.action
	action.Text = getFilesLabel
	_, _, err = bot.EditMessageText("✅ Membership verified. Tap Get Files to receive your selection.", &gotgbot.EditMessageTextOpts{
		ChatId:    userID,
		MessageId: prompt.messageID,
		ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{
			{button.Close(userID), action},
		}},
	})
	return err
}
