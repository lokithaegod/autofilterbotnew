package core

import (
	"context"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

func impButton(label, action string) gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: label, CallbackData: "imp|" + action}
}
func importTotals(list []mongo.ImportEvent) string {
	var movies, episodes, checks, skips, failed, none int
	for _, e := range list {
		switch e.Kind {
		case "movie":
			movies++
		case "episode":
			episodes++
		default:
			checks++
			skips += e.Duplicates
			if e.Kind == "failed" {
				failed++
			}
			if e.Kind == "unmatched" {
				none++
			}
		}
	}
	return fmt.Sprintf("🔎 Checks completed · %d\n📥 Files posted · %d (%d movies, %d episodes)\n♻️ Duplicate files skipped · %d\n🔍 No confirmed match · %d\n❌ Failed checks · %d", checks, movies+episodes, movies, episodes, skips, none, failed)
}
func statusView(list []mongo.ImportEvent, s mongo.ImportSettings, pending int64, now time.Time) (string, gotgbot.InlineKeyboardMarkup) {
	state := "🟢 Ready"
	if !importReady.Load() {
		state = "🟠 Waiting for linked channels or store"
	}
	pause := impButton("⏸ Pause", "pause")
	if s.Paused {
		state = "⏸ Paused for new checks"
		pause = impButton("▶️ Resume", "resume")
	}
	currentImport.Lock()
	title, source := currentImport.title, currentImport.source
	currentImport.Unlock()
	if title != "" {
		state += "\n🔎 Checking " + title
		if source != "" {
			state += " via @" + source
		}
	}
	toggle := impButton("🔔 Alerts ON · Turn off", "mute")
	if s.Muted {
		toggle = impButton("🔕 Alerts OFF · Turn on", "unmute")
	}
	text := fmt.Sprintf("📊 Auto Import · %s IST\n%s\n⏳ Ready in queue · %d\n\nToday since midnight\n%s\n\nDaily report at 9 PM IST", now.In(availabilityIST).Format("02 Jan 15:04:05"), state, pending, importTotals(list))
	if len(list) > 0 {
		text += "\nLatest · " + list[0].Title + " · " + list[0].Kind
	}
	return text, gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{impButton("🔄 Refresh", "status"), impButton("📋 History", "history")}, {pause, toggle}, {impButton("Retry failed today", "retry")}}}
}
func reportView(list []mongo.ImportEvent, end time.Time, page int) (string, gotgbot.InlineKeyboardMarkup) {
	// Keep file links together ahead of the detailed checks.
	ordered := make([]mongo.ImportEvent, 0, len(list))
	for _, e := range list {
		if e.Post > 0 {
			ordered = append(ordered, e)
		}
	}
	for _, e := range list {
		if e.Post == 0 {
			ordered = append(ordered, e)
		}
	}
	list = ordered
	const n = 7
	pages := (len(list) + n - 1) / n
	if pages == 0 {
		pages = 1
	}
	if page < 0 || page >= pages {
		page = 0
	}
	date := end.Format("20060102")
	action := func(i int) string { return fmt.Sprintf("list|%s|%d", date, i) }
	var text strings.Builder
	label := end.Format("02 Jan 15:04")
	if end.After(time.Now()) {
		label = "now"
	}
	fmt.Fprintf(&text, "📊 Cine Buddy · Import report\n%s – %s IST\n%s\n\nActivity · %d/%d\n", end.Add(-24*time.Hour).Format("02 Jan 15:04"), label, importTotals(list), page+1, pages)
	var rows [][]gotgbot.InlineKeyboardButton
	if len(list) == 0 {
		text.WriteString("No activity recorded in this period.")
	}
	for i, e := range list[page*n : min(len(list), (page+1)*n)] {
		label := e.Title + " · " + e.Kind
		if e.Post > 0 {
			name := []rune(e.Name)
			if len(name) > 125 {
				name = append(name[:124], '…')
			}
			label = fmt.Sprintf("%s · %s · %s", e.Kind, string(name), functions.FileSizeToString(e.Size))
			b := storeButton(e.Post)
			b.Text = fmt.Sprintf("📂 Open #%d", i+1)
			rows = append(rows, []gotgbot.InlineKeyboardButton{b})
		}
		fmt.Fprintf(&text, "#%d %s · %s\n", i+1, e.At.In(availabilityIST).Format("15:04"), label)
	}
	var nav []gotgbot.InlineKeyboardButton
	if page > 0 {
		nav = append(nav, impButton("‹ Back", action(page-1)))
	}
	if page+1 < pages {
		nav = append(nav, impButton("Next ›", action(page+1)))
	}
	if len(nav) > 0 {
		rows = append(rows, nav)
	}
	prev := end.AddDate(0, 0, -1)
	days := []gotgbot.InlineKeyboardButton{}
	if !prev.Before(requestDay(time.Now()).AddDate(0, 0, -30)) {
		days = append(days, impButton("Earlier", "list|"+prev.Format("20060102")+"|0"))
	}
	if end.Before(time.Now()) {
		days = append(days, impButton("Later", "list|"+end.AddDate(0, 0, 1).Format("20060102")+"|0"))
	}
	if len(days) > 0 {
		rows = append(rows, days)
	}
	rows = append(rows, []gotgbot.InlineKeyboardButton{impButton("Dashboard", "status"), impButton("Retry failed", "retry|"+date)})
	return text.String(), gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows}
}

var importActions = regexp.MustCompile(`^imp\|(status|history|queue[0-9]{1,5}|alertmute|alertstatus|pause|resume|mute|unmute|retry|list\|[0-9]{8}\|[0-9]{1,5}|retry\|[0-9]{8})$`)

func importDashboard(bot *gotgbot.Bot, u *ext.Context) error {
	id := importOwner.Load()
	if id <= 0 || u.EffectiveChat == nil || u.EffectiveUser == nil || u.EffectiveChat.Type != "private" || u.EffectiveChat.Id != id || u.EffectiveUser.Id != id || !containsI64(_app.Admins, id) {
		return nil
	}
	cb := u.CallbackQuery
	action := "status"
	now := time.Now()
	if cb != nil {
		if cb.Message == nil || !importActions.MatchString(cb.Data) {
			return nil
		}
		action = strings.TrimPrefix(cb.Data, "imp|")
	} else if u.Message != nil && strings.HasPrefix(strings.ToLower(u.Message.Text), "/importhistory") {
		action = "history"
	}
	ctx, cancel := context.WithTimeout(_app.Ctx, 7*time.Second)
	defer cancel()
	parts := strings.Split(action, "|")
	start, end, page := requestDay(now), now, 0
	history := parts[0] == "history" || parts[0] == "list"
	if history {
		end = reportCutoff(now)
		if !now.Before(end) {
			end = end.AddDate(0, 0, 1)
		}
		start = end.Add(-24 * time.Hour)
	}
	if len(parts) > 1 {
		d, err := time.ParseInLocation("20060102", parts[1], availabilityIST)
		if err != nil || d.Before(requestDay(now).AddDate(0, 0, -30)) || d.After(requestDay(now).AddDate(0, 0, 1)) {
			return nil
		}
		end = reportCutoff(d)
		start = end.Add(-24 * time.Hour)
		if len(parts) == 3 {
			page, _ = strconv.Atoi(parts[2])
		}
	}
	notice := ""
	switch parts[0] {
	case "alertmute", "mute", "unmute", "pause", "resume":
		if err := _app.DB.SetImportSwitch(ctx, action == "pause" || action == "resume", action == "mute" || action == "alertmute" || action == "pause"); err != nil {
			return err
		}
	case "retry":
		count, err := _app.DB.RetryImports(ctx, start, end)
		if err != nil {
			return err
		}
		notice = fmt.Sprintf("%d active failed requests queued", count)
	}
	if cb != nil {
		_, _ = cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: notice})
	}
	if strings.HasPrefix(action, "queue") {
		n, _ := strconv.Atoi(strings.TrimPrefix(action, "queue"))
		pending, e := _app.DB.PendingImports(ctx, now, n)
		if e != nil {
			return e
		}
		text, keys := queueView(pending, n, now)
		_, _, e = bot.EditMessageText(text, &gotgbot.EditMessageTextOpts{ChatId: id, MessageId: cb.Message.GetMessageId(), ReplyMarkup: keys})
		if e != nil && strings.Contains(e.Error(), "message is not modified") {
			return nil
		}
		return e
	}
	if !history {
		start, end = requestDay(now), now
	}
	list, err := _app.DB.ImportEvents(ctx, start, end)
	if err != nil {
		return err
	}
	var text string
	var keys gotgbot.InlineKeyboardMarkup
	if history {
		text, keys = reportView(list, end, page)
	} else {
		s, err := _app.DB.ImportSettings(ctx)
		if err != nil {
			return err
		}
		pending, err := _app.DB.ImportPending(ctx, now)
		if err != nil {
			return err
		}
		text, keys = statusView(list, s, pending, now)
	}
	keys.InlineKeyboard = append(keys.InlineKeyboard, []gotgbot.InlineKeyboardButton{impButton("⏳ Pending requests", "queue0")})
	if cb != nil && action != "alertmute" && action != "alertstatus" {
		_, _, err = bot.EditMessageText(text, &gotgbot.EditMessageTextOpts{ChatId: id, MessageId: cb.Message.GetMessageId(), ReplyMarkup: keys})
		if err != nil && strings.Contains(err.Error(), "message is not modified") {
			return nil
		}
		return err
	}
	_, err = bot.SendMessage(id, text, importMessageOptions(keys))
	return err
}

// Access stays restricted to the owner. Allow saving the delivered import message.
func importMessageOptions(keys gotgbot.InlineKeyboardMarkup) *gotgbot.SendMessageOpts {
	return &gotgbot.SendMessageOpts{ReplyMarkup: keys, ProtectContent: false}
}

func queueView(rows []mongo.PendingImport, page int, now time.Time) (string, gotgbot.InlineKeyboardMarkup) {
	var b strings.Builder
	fmt.Fprintf(&b, "⏳ Pending requests · last 24 hours\nPage %d · IST\n", page+1)
	if len(rows) == 0 {
		b.WriteString("No pending requests on this page.")
	}
	for _, r := range rows[:min(len(rows), 10)] {
		state := "Queued"
		if r.Retry.After(now) {
			switch {
			case r.Stage == "checking":
				state = "Checking"
			case r.Failed:
				state = "Retry after " + r.Retry.In(availabilityIST).Format("15:04")
			case r.Stage == "waiting":
				state = "Waiting for Telegram"
			}
		}
		fmt.Fprintf(&b, "\n%s · %s", requestLabel(r.RequestTitle), state)
	}
	var nav []gotgbot.InlineKeyboardButton
	add := func(name string, i int) { nav = append(nav, impButton(name, "queue"+strconv.Itoa(i))) }
	if page > 0 {
		add("‹ Back", page-1)
	}
	add("Refresh", page)
	if len(rows) > 10 {
		add("Next ›", page+1)
	}
	return b.String(), gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{nav, {impButton("History", "history"), impButton("Dashboard", "status")}}}
}
