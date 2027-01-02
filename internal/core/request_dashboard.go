package core

import (
	"bytes"
	"context"
	"encoding/csv"
	"fmt"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

const requestPageSize = 6

type requestView struct {
	action, period, filter string
	page                   int
	id                     string
}

var requestAction = regexp.MustCompile(`^rq\|(list|csv|view|alias|pick|edit|approve|cancel|check|done|ignore|open|stats|close)\|(1|y|7|30)\|(all|pending|recent|fulfilled|ignored)\|([0-9]{1,6})\|([a-f0-9]{24})?$`)

func parseRequestView(data string) (requestView, bool) {
	parts := requestAction.FindStringSubmatch(data)
	if parts == nil {
		return requestView{}, false
	}
	page, _ := strconv.Atoi(parts[4])
	v := requestView{parts[1], parts[2], parts[3], page, parts[5]}
	needsID := v.action != "list" && v.action != "close" && v.action != "csv"
	return v, needsID == (v.id != "")
}

func (v requestView) btn(text, action, id string) gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: text, CallbackData: fmt.Sprintf("rq|%s|%s|%s|%d|%s", action, v.period, v.filter, v.page, id)}
}
func (v requestView) window(now time.Time) (time.Time, time.Time, string) {
	d := requestDay(now)
	if v.period == "y" {
		return d.AddDate(0, 0, -1), d, "Yesterday"
	}
	days, _ := strconv.Atoi(v.period)
	name := "Today"
	if days > 1 {
		name = fmt.Sprintf("Last %d days", days)
	}
	return d.AddDate(0, 0, 1-days), d.AddDate(0, 0, 1), name
}

func requestRows(rows []mongo.RequestRow, filter string) []mongo.RequestRow {
	var out []mongo.RequestRow
	for _, r := range rows {
		if filter == "all" || filter == "recent" || filter == r.Item.Status {
			out = append(out, r)
		}
	}
	sort.Slice(out, func(i, j int) bool {
		a, b := out[i], out[j]
		if filter != "recent" && a.Item.AdminReview != b.Item.AdminReview {
			return a.Item.AdminReview
		}
		if filter != "recent" && a.Users != b.Users {
			return a.Users > b.Users
		}
		if !a.Last.Equal(b.Last) {
			return a.Last.After(b.Last)
		}
		return a.Item.ID < b.Item.ID
	})
	return out
}

type requestKeys [][]gotgbot.InlineKeyboardButton

func (v requestView) list(r mongo.RequestReport, now time.Time) (string, requestKeys) {
	_, _, label := v.window(now)
	rows := requestRows(r.Rows, v.filter)
	pages := max(1, (len(rows)+requestPageSize-1)/requestPageSize)
	v.page = min(v.page, pages-1)
	text := fmt.Sprintf("🎬 CINEBUDDY · REQUESTS\n%s · %s IST\n\n%d unique users · %d missed searches\n%d pending · %d fulfilled · %d ignored\n%d marked fulfilled during this period\n\n%s · %d titles · Page %d/%d", label, now.In(availabilityIST).Format("02 Jan 15:04"), r.Users, r.Searches, r.Pending, r.Fulfilled, r.Ignored, r.Completed, strings.ToUpper(v.filter), len(rows), v.page+1, pages)
	if len(rows) == 0 {
		text += "\nNo requests in this view."
	} else {
		text += "\nTap a title for details. Counts are unique users."
	}
	var keys requestKeys
	for i := v.page * requestPageSize; i < min((v.page+1)*requestPageSize, len(rows)); i++ {
		row := rows[i]
		title := requestLabel(row.Item)
		if row.Item.AdminReview {
			title = "📩 " + title
		}
		if len([]rune(title)) > 37 {
			title = string([]rune(title)[:36]) + "…"
		}
		keys = append(keys, []gotgbot.InlineKeyboardButton{v.btn(fmt.Sprintf("%d. %s · %d", i+1, title, row.Users), "view", row.Item.ID), v.btn("🔗 Alias", "alias", row.Item.ID)})
	}
	var nav []gotgbot.InlineKeyboardButton
	if v.page > 0 {
		w := v
		w.page--
		nav = append(nav, w.btn("‹ Previous", "list", ""))
	}
	if v.page+1 < pages {
		w := v
		w.page++
		nav = append(nav, w.btn("Next ›", "list", ""))
	}
	if len(nav) > 0 {
		keys = append(keys, nav)
	}
	period := func(s, p string) gotgbot.InlineKeyboardButton {
		w := v
		w.page = 0
		w.period = p
		if p == v.period {
			s = "✓ " + s
		}
		return w.btn(s, "list", "")
	}
	filter := func(s, f string) gotgbot.InlineKeyboardButton {
		w := v
		w.page = 0
		w.filter = f
		if f == v.filter {
			s = "✓ " + s
		}
		return w.btn(s, "list", "")
	}
	return text, append(keys, requestKeys{
		{period("Today", "1"), period("Yesterday", "y")},
		{period("7 days", "7"), period("30 days", "30")},
		{filter("🔥 Most requested", "all"), filter("🕘 Recent", "recent")},
		{filter("Pending", "pending"), filter("Fulfilled", "fulfilled"), filter("Ignored", "ignored")},
		{v.btn("📥 Export CSV", "csv", ""), v.btn("↻ Refresh", "list", "")},
		{v.btn("Close", "close", "")},
	}...)
}

func requestTime(t time.Time) string { return t.In(availabilityIST).Format("02 Jan 2006 15:04") }
func (v requestView) detail(ctx context.Context, now time.Time) (string, requestKeys, error) {
	q, err := _app.DB.RequestByID(ctx, v.id)
	if err != nil {
		return "", nil, err
	}
	note := ""
	switch v.action {
	case "check":
		found, err := checkRequest(ctx, q)
		if err != nil {
			return "", nil, err
		}
		note = "\n🔍 No matching file found."
		if found {
			note = "\n✅ Matching file found."
		}
	case "done", "ignore", "open":
		target := map[string]string{"done": mongo.Fulfilled, "ignore": mongo.Ignored, "open": mongo.Pending}[v.action]
		// Stale action buttons must not overwrite a different admin decision.
		if (v.action == "open" && q.Status != mongo.Pending) || (v.action != "open" && q.Status == mongo.Pending) {
			if _, err = _app.DB.SetRequestStatus(ctx, q.ID, q.Status, target, now); err != nil {
				return "", nil, err
			}
		}
	}
	day := requestDay(now)
	report, err := _app.DB.RequestStats(ctx, day.AddDate(0, 0, -29), day.AddDate(0, 0, 1), v.id)
	if err != nil || len(report.Rows) == 0 {
		return "", nil, fmt.Errorf("request no longer active")
	}
	row := report.Rows[0]
	q = row.Item
	demand := "Normal"
	if row.Users >= 50 {
		demand = "High"
	} else if row.Users >= 10 {
		demand = "Rising"
	}
	text := fmt.Sprintf("🎬 %s\n%s · %s demand%s\n\nLast 30 days · IST\n%d unique users · %d missed searches\nFirst request · %s\nLatest · %s", requestLabel(q), strings.ToUpper(q.Status), demand, note, row.Users, row.Searches, requestTime(row.First), requestTime(row.Last))
	if q.AdminReview {
		text += "\n📩 User requested admin review."
	}
	if v.action == "stats" {
		text += "\n\nPeriod · Users / Searches"
		for _, p := range []string{"1", "y", "7"} {
			start, end, name := (requestView{period: p}).window(now)
			count, err := _app.DB.RequestStats(ctx, start, end, q.ID)
			if err != nil {
				return "", nil, err
			}
			text += fmt.Sprintf("\n%s · %d / %d", name, count.Users, count.Searches)
		}
	}
	keys := requestKeys{{v.btn("🔗 Related aliases", "alias", q.ID), requestGoogle(q)}, {v.btn("🔍 Check availability", "check", q.ID), v.btn("📊 Statistics", "stats", q.ID)}}
	if q.Status == mongo.Pending {
		keys = append(keys, []gotgbot.InlineKeyboardButton{v.btn("✅ Mark fulfilled", "done", q.ID), v.btn("Ignore", "ignore", q.ID)})
	} else {
		keys = append(keys, []gotgbot.InlineKeyboardButton{v.btn("Reopen request", "open", q.ID)})
	}
	keys = append(keys, []gotgbot.InlineKeyboardButton{v.btn("‹ Back", "list", ""), v.btn("Close", "close", "")})
	return text, keys, nil
}

func requestCSV(rows []mongo.RequestRow) ([]byte, error) {
	var buf bytes.Buffer
	w := csv.NewWriter(&buf)
	w.Write([]string{"Title", "Year", "Audio", "Status", "Unique users", "Missed searches", "First (IST)", "Latest (IST)"})
	for _, row := range rows {
		q := row.Item
		title := strings.TrimSpace(q.Title)
		if strings.ContainsAny(title[:min(1, len(title))], "=+-@") {
			title = "'" + title
		}
		w.Write([]string{title, q.Year, q.Audio, q.Status, strconv.Itoa(row.Users), strconv.Itoa(row.Searches), requestTime(row.First), requestTime(row.Last)})
	}
	w.Flush()
	return buf.Bytes(), w.Error()
}

func RequestDashboard(bot *gotgbot.Bot, ctx *ext.Context) error {
	if ctx.EffectiveUser == nil || ctx.EffectiveChat == nil || ctx.EffectiveChat.Type != "private" || ctx.EffectiveChat.Id != ctx.EffectiveUser.Id || !containsI64(_app.Admins, ctx.EffectiveUser.Id) {
		if ctx.CallbackQuery != nil {
			_, _ = ctx.CallbackQuery.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Private admin access only."})
		}
		return nil
	}
	chat := ctx.EffectiveChat.Id
	v := requestView{action: "list", period: "1", filter: "pending"}
	if cb := ctx.CallbackQuery; cb != nil {
		_, _ = cb.Answer(bot, nil)
		var ok bool
		v, ok = parseRequestView(cb.Data)
		if !ok || cb.Message == nil || cb.Message.GetChat().Id != chat {
			return nil
		}
		if v.action == "close" {
			_, err := bot.DeleteMessage(chat, cb.Message.GetMessageId(), nil)
			return err
		}
	}
	dbctx, cancel := context.WithTimeout(_app.Ctx, 20*time.Second)
	defer cancel()
	now := time.Now()
	var text string
	var keys requestKeys
	var err error
	if v.action == "list" || v.action == "csv" {
		start, end, _ := v.window(now)
		var report mongo.RequestReport
		report, err = _app.DB.RequestStats(dbctx, start, end, "")
		if err == nil && v.action == "csv" {
			rows := requestRows(report.Rows, v.filter)
			if len(rows) == 0 {
				_, err = bot.SendMessage(chat, "No matching requests to export.", nil)
				return err
			}
			data, e := requestCSV(rows)
			if e != nil {
				return e
			}
			name := fmt.Sprintf("requests-%s-%s-%s.csv", v.filter, start.Format("20060102"), end.AddDate(0, 0, -1).Format("20060102"))
			_, err = bot.SendDocument(chat, gotgbot.InputFileByReader(name, bytes.NewReader(data)), &gotgbot.SendDocumentOpts{Caption: fmt.Sprintf("%d titles · IST · %s", len(rows), v.filter)})
			return err
		}
		if err == nil {
			text, keys = v.list(report, now)
		}
	} else if v.action == "alias" {
		text, keys, err = v.aliasPanel(dbctx, chat)
	} else if v.action == "pick" || v.action == "edit" || v.action == "approve" || v.action == "cancel" {
		text, keys, err = v.reviewAlias(dbctx, bot, chat)
		if err == nil && text == "" {
			return nil
		}
	} else {
		text, keys, err = v.detail(dbctx, now)
	}
	if err != nil {
		_app.Log.Warn("request dashboard action failed", zap.Error(err))
		_, err = bot.SendMessage(chat, "Could not load this request. Try /requests again.", nil)
		return err
	}
	markup := gotgbot.InlineKeyboardMarkup{InlineKeyboard: keys}
	if cb := ctx.CallbackQuery; cb != nil {
		_, _, err = bot.EditMessageText(text, &gotgbot.EditMessageTextOpts{ChatId: chat, MessageId: cb.Message.GetMessageId(), ReplyMarkup: markup})
		if err != nil && strings.Contains(err.Error(), "message is not modified") {
			return nil
		}
	} else {
		_, err = bot.SendMessage(chat, text, &gotgbot.SendMessageOpts{ReplyMarkup: markup})
	}
	return err
}
