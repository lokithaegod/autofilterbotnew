package core

import (
	"context"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

func premiumSearchRows(ctx context.Context, bot *gotgbot.Bot, userID int64, search movieSearch) ([][]gotgbot.InlineKeyboardButton, error) {
	expiry, err := _app.DB.PremiumExpiry(ctx, userID)
	if err != nil || !expiry.After(time.Now()) {
		return nil, err
	}
	cursor, err := _app.DB.SearchPremiumFiles(ctx, search.title, search.year, 100)
	if err != nil {
		return nil, err
	}
	defer cursor.Close(ctx)
	pages, err := collectSearchFiles(ctx, cursor, 10, 10, search.audio, _app.DB.FindTamilDubCaptionTags, false)
	if err != nil || len(pages) == 0 {
		return nil, err
	}
	autofilter.SortSearchResults(pages, search.title)
	rows := [][]gotgbot.InlineKeyboardButton{{{Text: "⭐ Premium Malayalam Muxed Files", CallbackData: "ignore"}}}
	return append(rows, pages[0].Process(userID, bot.Username, premiumButtonOptions{_app.Config})...), nil
}

type premiumButtonOptions struct {
	autofilter.ProcessFilesOptions
}

func (premiumButtonOptions) GetSizeButton() bool { return false }
