package core

import (
	"fmt"
	"strings"
	"unicode"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"golang.org/x/text/unicode/norm"
)

func listCandidate(m *gotgbot.Message, admin bool) bool {
	return admin && m.Chat.Type == "private" && m.From != nil && m.Chat.Id == m.From.Id && m.ForwardOrigin == nil && m.ReplyToMessage == nil && strings.Contains(m.Text, "✅") && !strings.HasPrefix(strings.TrimSpace(m.Text), "/")
}

// Only the marked titles generate links. Keep any heading and the original
// formatting on the copied Telegram message.
func listKeyboard(username, text string) (gotgbot.InlineKeyboardMarkup, error) {
	var keys gotgbot.InlineKeyboardMarkup
	seen := map[string]bool{}
	for i, line := range strings.Split(text, "\n") {
		if !strings.Contains(line, "✅") {
			continue
		}
		title := strings.TrimSpace(strings.Trim(strings.TrimSpace(norm.NFKC.String(line)), "✅\ufe0f"))
		token := posterToken(title)
		query := movieQuery(token)
		if query == "" || strings.Contains(title, "✅") || strings.IndexFunc(title, func(r rune) bool { return unicode.IsLetter(r) && r > 127 }) >= 0 {
			return gotgbot.InlineKeyboardMarkup{}, fmt.Errorf("Please use a shorter English title on line %d and put ✅ at the end.", i+1)
		}
		key := strings.ToLower(query)
		if seen[key] {
			continue
		}
		seen[key] = true
		if len(seen) > 20 {
			return gotgbot.InlineKeyboardMarkup{}, fmt.Errorf("Please split this list into messages of up to 20 movies each.")
		}
		btn := posterKeyboard(username, token).InlineKeyboard[0][0]
		btn.Text = "📥 " + query
		keys.InlineKeyboard = append(keys.InlineKeyboard, []gotgbot.InlineKeyboardButton{btn})
	}
	if len(seen) == 0 {
		return keys, fmt.Errorf("Mark each movie with ✅.")
	}
	return keys, nil
}

func sendMovieList(bot *gotgbot.Bot, m *gotgbot.Message) error {
	keys, err := listKeyboard(bot.Username, m.Text)
	if err != nil {
		_, err = m.Reply(bot, err.Error(), nil)
		return err
	}
	keys.InlineKeyboard = append(keys.InlineKeyboard, []gotgbot.InlineKeyboardButton{{Text: "📢 Publish to Both", Style: "primary", CallbackData: posterPublishAction}})
	_, err = bot.CopyMessage(m.Chat.Id, m.Chat.Id, m.MessageId, &gotgbot.CopyMessageOpts{ReplyMarkup: keys})
	return err
}

func previewLinks(username string, m *gotgbot.Message) (gotgbot.InlineKeyboardMarkup, bool) {
	var keys gotgbot.InlineKeyboardMarkup
	if m.Text != "" {
		var err error
		keys, err = listKeyboard(username, m.Text)
		if err != nil {
			return keys, false
		}
	} else {
		token := posterToken(m.Caption)
		if token == "" {
			return keys, false
		}
		keys = posterKeyboard(username, token)
	}
	rows := m.ReplyMarkup.InlineKeyboard
	n := len(keys.InlineKeyboard)
	if len(rows) != n+1 || len(rows[n]) != 1 || rows[n][0].CallbackData != posterPublishAction {
		return keys, false
	}
	for i, row := range keys.InlineKeyboard {
		if len(rows[i]) != 1 || rows[i][0].Url != row[0].Url || rows[i][0].Text != row[0].Text {
			return keys, false
		}
	}
	return keys, true
}
