package core

import (
	"regexp"
	"strings"

	"github.com/Jisin0/autofilterbot/pkg/conversation"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"golang.org/x/text/unicode/norm"
)

const movieSearchPrefix = "search_"

var (
	movieLabel        = regexp.MustCompile(`(?im)^[^a-z0-9\n]*(?:(?:movies?|(?:(?:web|tv)[ \t]+)?series)(?:[ \t]+(?:name|title))?|title)[ \t]*[:–—-][ \t]*([^\n]*)`)
	legacySeriesLabel = regexp.MustCompile(`(?i)^(?:(?:web|tv) )?series (?:name|title)(?: |$)`)
	titleWords        = regexp.MustCompile(`[A-Za-z0-9]+`)
	searchToken       = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)
)

func posterCandidate(m *gotgbot.Message, admin bool) bool {
	return admin && m.Chat.Type == "private" && m.From != nil && m.Chat.Id == m.From.Id &&
		m.ForwardOrigin == nil && m.MediaGroupId == "" && strings.TrimSpace(m.Caption) != "" &&
		isDonationReceipt(m) && !conversation.ActiveListeners.HasMatch(m)
}

func posterToken(caption string) string {
	title := strings.TrimSpace(norm.NFKC.String(caption))
	if match := movieLabel.FindStringSubmatch(title); match != nil {
		title = strings.TrimSpace(match[1])
	} else {
		title, _, _ = strings.Cut(title, "\n")
	}
	if strings.ContainsAny(title, "@/") || strings.Contains(strings.ToLower(title), "t.me") {
		return ""
	}
	words := titleWords.FindAllString(strings.ReplaceAll(title, "'", ""), -1)
	token := movieSearchPrefix + strings.Join(words, "_")
	if movieQuery(token) == "" {
		return ""
	}
	return token
}

func movieQuery(token string) string {
	if len(token) > 64 || !strings.HasPrefix(token, movieSearchPrefix) || !searchToken.MatchString(token) {
		return ""
	}
	query := strings.Join(titleWords.FindAllString(strings.TrimPrefix(token, movieSearchPrefix), -1), " ")
	// Older published buttons include the caption label in their start payload.
	query = legacySeriesLabel.ReplaceAllString(query, "")
	if len(query) < 2 {
		return ""
	}
	return query
}

func openMovieSearch(bot *gotgbot.Bot, ctx *ext.Context, token string) error {
	query := movieQuery(token)
	if query == "" {
		_, err := ctx.Message.Reply(bot, "This search link is invalid. Send the movie name here to search.", nil)
		return err
	}
	// Keep the original command intact for the other dispatcher groups.
	update, msg := *ctx.Update, *ctx.Message
	msg.Text, msg.Entities = query, nil
	update.Message = &msg
	return Autofilter(bot, ext.NewContext(bot, &update, ctx.Data))
}

func posterKeyboard(username, token string) gotgbot.InlineKeyboardMarkup {
	return gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{
		{Text: "📥 Download Movie", Style: "success", Url: "https://t.me/" + username + "?start=" + token},
	}}}
}

func sendMoviePoster(bot *gotgbot.Bot, m *gotgbot.Message) error {
	token := posterToken(m.Caption)
	if token == "" {
		_, err := m.Reply(bot, "Please resend the poster with a short English title like “Movie Name : The Chaser (2008)” in the caption.", nil)
		return err
	}
	keyboard := posterKeyboard(bot.Username, token)
	keyboard.InlineKeyboard = append(keyboard.InlineKeyboard, []gotgbot.InlineKeyboardButton{{
		Text: "📢 Publish to Both", Style: "primary", CallbackData: posterPublishAction,
	}})
	_, err := bot.CopyMessage(m.Chat.Id, m.Chat.Id, m.MessageId, &gotgbot.CopyMessageOpts{ReplyMarkup: keyboard})
	return err
}
