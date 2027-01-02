package core

import (
	"context"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

var importNoise = regexp.MustCompile(`(?i)^(?:sub|subs|subtitle[s]?|malayalam sub[s]?|dubbed|dub|ok|thank you|thanks|hi|hello|pls|please)$`)
var privateNonTitle = regexp.MustCompile(`(?i)[\r\n@/:=₹]|\b(?:otp|password|passcode|utr|upi|receipt|payment|transaction|razorpay|redeem|account number|phone number)\b|[0-9]{5,}`)

type privateCheck struct {
	owner int64
	query mongo.RequestTitle
	until time.Time
}

var pendingChecks = struct {
	sync.Mutex
	items map[string]privateCheck
}{items: make(map[string]privateCheck)}

func eligibleDM(m *gotgbot.Message) bool {
	return m != nil && m.From != nil && !m.From.IsBot && m.From.Id > 0 && m.Chat.Type == "private" && m.Chat.Id == m.From.Id && m.SenderChat == nil && m.ForwardOrigin == nil && m.ReplyToMessage == nil && m.ViaBot == nil && !autofilter.IsBadQuery(m.Text, m.Entities) && !privateNonTitle.MatchString(m.Text)
}
func privateImport(m *gotgbot.Message, s movieSearch, found bool) []gotgbot.InlineKeyboardButton {
	if !eligibleDM(m) || (importNoise.MatchString(s.title) && !functions.YearQualifiedGreeting(s.title, s.year)) {
		return nil
	}
	// The search has already resolved title aliases. Keep raw messages out of the queue.
	q, ok := requestQuery(m.Text, s, nil)
	if !ok || importQuery(q.Title, q.Year, q.Audio) == "" {
		return nil
	}
	if found {
		queueDiscussion(m, s)
		return nil
	}
	now := time.Now()
	pendingChecks.Lock()
	defer pendingChecks.Unlock()
	for token, v := range pendingChecks.items {
		if !now.Before(v.until) {
			delete(pendingChecks.items, token)
		}
	}
	if len(pendingChecks.items) >= 2048 {
		return nil
	}
	token := "dmcheck|" + functions.RandString(20)
	pendingChecks.items[token] = privateCheck{m.From.Id, q, now.Add(10 * time.Minute)}
	return []gotgbot.InlineKeyboardButton{{Text: "🔎 Send title to ProSearch", CallbackData: token}}
}
func addImportPrompt(rows [][]gotgbot.InlineKeyboardButton, row []gotgbot.InlineKeyboardButton) [][]gotgbot.InlineKeyboardButton {
	if len(row) == 0 {
		return rows
	}
	return append([][]gotgbot.InlineKeyboardButton{row}, rows...)
}
func takePrivateCheck(key string, id int64, now time.Time) (mongo.RequestTitle, bool) {
	pendingChecks.Lock()
	defer pendingChecks.Unlock()
	v, ok := pendingChecks.items[key]
	if !ok || v.owner != id || !now.Before(v.until) {
		return mongo.RequestTitle{}, false
	}
	delete(pendingChecks.items, key)
	return v.query, true
}
func confirmPrivateImport(bot *gotgbot.Bot, u *ext.Context) error {
	cb := u.CallbackQuery
	if cb == nil || !strings.HasPrefix(cb.Data, "dmcheck|") {
		return nil
	}
	answer := func(s string) error {
		_, e := cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: s, ShowAlert: true})
		return e
	}
	if cb.Message == nil || cb.Message.GetChat().Type != "private" || cb.Message.GetChat().Id != cb.From.Id || cb.From.IsBot {
		return answer("Use your own private search.")
	}
	if !importReady.Load() {
		return answer("ProSearch is unavailable. Try again later.")
	}
	if blocked, e := _app.DB.IsUserBlocked(cb.From.Id); e != nil || blocked {
		return answer("Search unavailable.")
	}
	q, ok := takePrivateCheck(cb.Data, cb.From.Id, time.Now())
	if !ok {
		return answer("Already used or expired. Search again to request a new check.")
	}
	ctx, cancel := context.WithTimeout(_app.Ctx, 3*time.Second)
	defer cancel()
	watchImport(ctx, cb.From.Id, q)
	if _app.DB.QueueImport(ctx, q, time.Now()) != nil {
		return answer("Could not queue the title. Please search again.")
	}
	return answer("Title queued for ProSearch. I’ll DM you if a matching file is added within 24 hours.")
}
