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
var privateNonTitle = regexp.MustCompile(`(?i)[\r\n@/:=₹]|\b(?:otp|password|passcode|utr|upi|receipt|payment|transaction|razorpay|redeem|account|phone|mobile|secret|email|pin|cvv|bank|address|refund|subscription|contact|login|credit card|debit card|my number|call me|dm me|how are you|please help|good morning|good night|bot down|not working)\b|[0-9]{5,}`)

type privateCheck struct {
	owner, chat int64
	query       mongo.RequestTitle
	until       time.Time
}

var pendingChecks = struct {
	sync.Mutex
	items map[string]privateCheck
}{items: make(map[string]privateCheck)}

func eligibleDM(m *gotgbot.Message) bool {
	return m != nil && m.From != nil && !m.From.IsBot && m.From.Id > 0 && m.Chat.Type == "private" && m.Chat.Id == m.From.Id && m.SenderChat == nil && m.ForwardOrigin == nil && m.ReplyToMessage == nil && m.ViaBot == nil && !autofilter.IsBadQuery(m.Text, m.Entities) && !privateNonTitle.MatchString(m.Text)
}

// Only direct searches can enter this path. Never forward the raw message.
var conversationText = regexp.MustCompile(`(?i)^(?:hello |hey |hi |can you |could you |please |i need |my name |i am |where is |how do |why |send me |thank |sorry |admin |bro )`)
var privateDigits = regexp.MustCompile(`(?:[0-9][ .()+_-]*){7,}`)

func privateTitle(m *gotgbot.Message, s movieSearch) (mongo.RequestTitle, bool) {
	if !eligibleDM(m) || privateDigits.MatchString(m.Text) || (importNoise.MatchString(s.title) && !functions.YearQualifiedGreeting(s.title, s.year)) {
		return mongo.RequestTitle{}, false
	}
	q, ok := requestQuery(m.Text, s, nil)
	if !ok || importQuery(q.Title, q.Year, q.Audio) == "" || privateNonTitle.MatchString(q.Title) {
		return mongo.RequestTitle{}, false
	}
	return q, true
}

func queuePrivateMiss(parent context.Context, m *gotgbot.Message, q mongo.RequestTitle) string {
	ctx, cancel := context.WithTimeout(parent, 3*time.Second)
	defer cancel()
	if !importReady.Load() {
		return "Automatic search is temporarily unavailable."
	}
	now := time.Now()
	a := mongo.AvailabilityAlert{UserID: m.From.Id, Title: q.Title, Year: q.Year, Audio: q.Audio}
	if err := _app.DB.WatchImport(ctx, a, newImportPlan(q.Title, q.Year, q.Audio).title, now); err != nil {
		return "Could not queue the search. Please try again."
	}
	if err := _app.DB.QueueImport(ctx, q, now); err != nil {
		return "Could not queue the search. Please try again."
	}
	return "🔎 Queued for ProSearch. I’ll message you if a matching file is added within 24 hours."
}

func adminRequestButton(owner int64, q mongo.RequestTitle) []gotgbot.InlineKeyboardButton {
	return reviewButton(owner, owner, q)
}
func reviewButton(owner, chat int64, q mongo.RequestTitle) []gotgbot.InlineKeyboardButton {
	if owner <= 0 || chat == 0 {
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
	token := "askadmin|" + functions.RandString(20)
	pendingChecks.items[token] = privateCheck{owner, chat, q, now.Add(10 * time.Minute)}
	return []gotgbot.InlineKeyboardButton{{Text: "📩 Request Admin to Add Files", Style: "primary", CallbackData: token}}
}
func addImportPrompt(rows [][]gotgbot.InlineKeyboardButton, row []gotgbot.InlineKeyboardButton) [][]gotgbot.InlineKeyboardButton {
	if len(row) == 0 {
		return rows
	}
	return append([][]gotgbot.InlineKeyboardButton{row}, rows...)
}
func takeReview(key string, id, chat int64, now time.Time) (mongo.RequestTitle, bool) {
	pendingChecks.Lock()
	defer pendingChecks.Unlock()
	v, ok := pendingChecks.items[key]
	if !ok || v.owner != id || v.chat != chat || !now.Before(v.until) {
		return mongo.RequestTitle{}, false
	}
	delete(pendingChecks.items, key)
	return v.query, true
}
func requestAdminReview(bot *gotgbot.Bot, u *ext.Context) error {
	cb := u.CallbackQuery
	if cb == nil || !strings.HasPrefix(cb.Data, "askadmin|") {
		return nil
	}
	answer := func(s string) error {
		_, e := cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: s, ShowAlert: true})
		return e
	}
	if cb.Message == nil || cb.From.IsBot {
		return answer("Use your own search.")
	}
	if blocked, e := _app.DB.IsUserBlocked(cb.From.Id); e != nil || blocked {
		return answer("Search unavailable.")
	}
	q, ok := takeReview(cb.Data, cb.From.Id, cb.Message.GetChat().Id, time.Now())
	if !ok {
		return answer("Only the requester can use this once. Search again if expired.")
	}
	ctx, cancel := context.WithTimeout(_app.Ctx, 3*time.Second)
	defer cancel()
	ok, err := _app.DB.FlagAdminRequest(ctx, q, time.Now())
	if err != nil {
		return answer("Could not flag the request. Please search again.")
	}
	if !ok {
		return answer("This request is no longer pending.")
	}
	return answer("✅ Your request is flagged for admin review.")
}
