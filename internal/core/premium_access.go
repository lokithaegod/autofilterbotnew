package core

import (
	"context"
	"fmt"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

func premiumSearchPages(ctx context.Context, userID int64, search movieSearch, perPage int) ([]autofilter.Files, error) {
	expiry, err := _app.DB.PremiumExpiry(ctx, userID)
	if err != nil || !expiry.After(time.Now()) {
		return nil, err
	}
	const maxResults = 500
	cursor, err := _app.DB.SearchPremiumFiles(ctx, search.title, search.year, maxResults)
	if err != nil {
		return nil, err
	}
	defer cursor.Close(ctx)
	pages, err := collectSearchFiles(ctx, cursor, maxResults, perPage, search.audio, _app.DB.FindTamilDubCaptionTags, false)
	if err != nil {
		return nil, err
	}
	autofilter.SortSearchResults(pages, search.title)
	return pages, nil
}

func premiumSearchKeyboard(result *autofilter.SearchResult, page int, username string, opts autofilter.ProcessFilesOptions) [][]gotgbot.InlineKeyboardButton {
	rows := [][]gotgbot.InlineKeyboardButton{{{Text: "⭐ Premium Malayalam Muxed Files", CallbackData: "ignore"}}}
	rows = append(rows, result.PremiumFiles[page].Process(result.ChatID, username, premiumButtonOptions{opts})...)
	return append(rows, premiumAwareFooter(result, page))
}

// Premium pages use negative callback indices, keeping the free page
// indices used by filters and selection intact.
func premiumAwareFooter(result *autofilter.SearchResult, position int) []gotgbot.InlineKeyboardButton {
	premiumCount := len(result.PremiumFiles)
	total := premiumCount + len(result.Files)
	callbackIndex := func(index int) int {
		if index < premiumCount {
			return -index - 1
		}
		return index - premiumCount
	}
	buttons := make([]gotgbot.InlineKeyboardButton, 0, 3)
	if position > 0 {
		buttons = append(buttons, backButton(result.UniqueId, callbackIndex(position-1)))
	}
	buttons = append(buttons, gotgbot.InlineKeyboardButton{Text: fmt.Sprintf("📑 𝗣𝗔𝗚𝗘 %d/%d", position+1, total), CallbackData: "ignore"})
	if position+1 < total {
		buttons = append(buttons, nextButton(result.UniqueId, callbackIndex(position+1)))
	}
	return buttons
}

type premiumButtonOptions struct {
	autofilter.ProcessFilesOptions
}

func (premiumButtonOptions) GetSizeButton() bool { return false }
