package core

import (
	"bytes"
	_ "embed"
	"sync"

	"github.com/PaulSonOfLars/gotgbot/v2"
)

//go:embed cinebuddy.mp4
var welcomeVideo []byte

// Telegram file IDs are bot-specific. Cache only in memory until restart.
var welcomeIDs sync.Map

func sendWelcomeAnimation(bot *gotgbot.Bot, chatID int64, caption string, keyboard gotgbot.InlineKeyboardMarkup) error {
	opts := &gotgbot.SendAnimationOpts{
		Caption:     caption,
		ParseMode:   gotgbot.ParseModeHTML,
		ReplyMarkup: keyboard,
	}
	if id, ok := welcomeIDs.Load(bot.Id); ok {
		_, err := bot.SendAnimation(chatID, gotgbot.InputFileByID(id.(string)), opts)
		if err != nil {
			welcomeIDs.CompareAndDelete(bot.Id, id)
		}
		return err
	}
	file := gotgbot.InputFileByReader("cinebuddy.mp4", bytes.NewReader(welcomeVideo))
	sent, err := bot.SendAnimation(chatID, file, opts)
	if err == nil && sent != nil && sent.Animation != nil && sent.Animation.FileId != "" {
		welcomeIDs.Store(bot.Id, sent.Animation.FileId)
	}
	return err
}
