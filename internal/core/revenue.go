package core

import (
	"bytes"
	"context"
	"encoding/csv"
	"fmt"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

const revSearch = "Reply with a subscriber’s Telegram ID or @username."
const revMonth = "200601"
const revPage = 8

type revTotal struct {
	sum   int64
	count int
}

func (t *revTotal) add(p int64) { t.sum += p; t.count++ }

type revMember struct {
	all, month revTotal
	username   string
}
type revBook struct {
	now, month, day  time.Time
	people           map[int64]*revMember
	months           map[string]revTotal
	plans            map[int]revTotal
	today, week, all int64
	unique, first    int
	rows             []mongo.PaidReceipt
	view             string
	user             int64
}

func monthStart(now time.Time) time.Time {
	t := now.In(availabilityIST)
	return time.Date(t.Year(), t.Month(), 1, 0, 0, 0, 0, availabilityIST)
}
func newBook(now, month time.Time, view string, user int64) *revBook {
	t := now.In(availabilityIST)
	return &revBook{now: t, month: month, view: view, user: user, day: time.Date(t.Year(), t.Month(), t.Day(), 0, 0, 0, 0, availabilityIST), people: map[int64]*revMember{}, months: map[string]revTotal{}, plans: map[int]revTotal{}}
}

var validHandle = regexp.MustCompile(`^[A-Za-z0-9_]{1,32}$`)

func (b *revBook) add(p mongo.PaidReceipt) {
	p.Time = p.Time.In(availabilityIST)
	if !validHandle.MatchString(p.Username) {
		p.Username = ""
	}
	m := b.people[p.User]
	if m == nil {
		m = &revMember{}
		b.people[p.User] = m
	}
	m.username = p.Username
	key := p.Time.Format(revMonth)
	total := b.months[key]
	total.add(p.Paise)
	b.months[key] = total
	b.all += p.Paise
	if !p.Time.Before(b.day) {
		b.today += p.Paise
	}
	if !p.Time.Before(b.day.AddDate(0, 0, -6)) {
		b.week += p.Paise
	}
	if key == b.month.Format(revMonth) {
		if m.month.count == 0 {
			b.unique++
		}
		if m.all.count == 0 {
			b.first++
		}
		m.month.add(p.Paise)
		plan := b.plans[p.Days]
		plan.add(p.Paise)
		b.plans[p.Days] = plan
		if b.view == "tx" || b.view == "csv" {
			b.rows = append(b.rows, p)
		}
	}
	if b.view == "user" && p.User == b.user {
		b.rows = append(b.rows, p)
	}
	m.all.add(p.Paise)
}
func (b *revBook) summary() string {
	total := b.months[b.month.Format(revMonth)]
	avg := int64(0)
	if total.count > 0 {
		avg = (total.sum + int64(total.count)/2) / int64(total.count)
	}
	return fmt.Sprintf("💎 CINE BUDDY · %s\n\n💰 Revenue %s\n👥 Unique payers %d\n🧾 Approved payments %d\n🆕 First recorded payments %d\n🔄 Repeat payments %d\n📊 Average %s\n\nToday %s · Last 7 days %s\nAll time %s\nUpdated %s IST", b.month.Format("January 2006"), amountLabel(total.sum), b.unique, total.count, b.first, total.count-b.first, amountLabel(avg), amountLabel(b.today), amountLabel(b.week), amountLabel(b.all), b.now.Format("02 Jan 15:04"))
}
func (b *revBook) export() ([]byte, error) {
	var buf bytes.Buffer
	w := csv.NewWriter(&buf)
	w.Write([]string{"Approved (IST)", "Telegram ID", "Username", "Amount (INR)", "Days"})
	for _, p := range b.rows {
		w.Write([]string{p.Time.Format("2006-01-02 15:04:05"), strconv.FormatInt(p.User, 10), p.Username, strings.TrimPrefix(amountLabel(p.Paise), "₹"), strconv.Itoa(p.Days)})
	}
	w.Flush()
	return buf.Bytes(), w.Error()
}
func (b *revBook) ids(view, query string) []int64 {
	var ids []int64
	for id, m := range b.people {
		if view == "subs" && m.month.count == 0 {
			continue
		}
		if view == "find" && query != strconv.FormatInt(id, 10) && !(query != "" && strings.EqualFold(query, m.username)) {
			continue
		}
		ids = append(ids, id)
	}
	sort.Slice(ids, func(i, j int) bool {
		a, c := b.people[ids[i]], b.people[ids[j]]
		x, y := a.all.sum, c.all.sum
		if view == "subs" {
			x, y = a.month.sum, c.month.sum
		}
		if x == y {
			return ids[i] < ids[j]
		}
		return x > y
	})
	if view == "top" && len(ids) > 10 {
		ids = ids[:10]
	}
	return ids
}

type revButton = gotgbot.InlineKeyboardButton

func (b *revBook) button(label, view string, page int, user int64) revButton {
	return revButton{Text: label, CallbackData: fmt.Sprintf("rev|%s|%s|%d|%d", view, b.month.Format(revMonth), page, user)}
}
func (b *revBook) render(page int, query string, expiry time.Time) (string, gotgbot.InlineKeyboardMarkup) {
	var keys [][]revButton
	row := func(btn ...revButton) { keys = append(keys, btn) }
	btn := func(label, v string) revButton { return b.button(label, v, 0, 0) }
	title := b.month.Format("Jan 2006")
	text := ""
	bounds := func(n int) (int, int) {
		last := max(0, (n-1)/revPage)
		page = min(page, last)
		var nav []revButton
		if page > 0 {
			nav = append(nav, b.button("◀ Previous", b.view, page-1, b.user))
		}
		if page < last {
			nav = append(nav, b.button("Next ▶", b.view, page+1, b.user))
		}
		if len(nav) > 0 {
			row(nav...)
		}
		if n == 0 {
			text += "\nNo recorded payments."
		}
		return page * revPage, min(n, (page+1)*revPage)
	}
	switch b.view {
	case "home":
		text = b.summary()
		prev := btn("◀ Previous month", "home")
		prev.CallbackData = "rev|home|" + b.month.AddDate(0, -1, 0).Format(revMonth) + "|0|0"
		nav := []revButton{prev}
		if b.month.Before(monthStart(b.now)) {
			nav = append(nav, revButton{Text: "Next month ▶", CallbackData: "rev|home|" + b.month.AddDate(0, 1, 0).Format(revMonth) + "|0|0"})
		}
		row(nav...)
		row(btn("👥 Subscribers", "subs"), btn("📊 Plan details", "plans"))
		row(btn("🧾 Transactions", "tx"), btn("📈 Monthly report", "months"))
		row(btn("🏆 Top 10", "top"), btn("🔍 Search user", "search"))
		row(btn("📥 Export CSV", "csv"), btn("🔄 Refresh", "home"))
	case "plans":
		text = "📊 Granted plans · " + title
		for _, tier := range supportTiers {
			t := b.plans[tier.days]
			text += fmt.Sprintf("\n%d days · %d payments · %s", tier.days, t.count, amountLabel(t.sum))
		}
	case "months":
		text = "📈 Monthly report · IST\nPayments · Revenue · Change vs prior month"
		start := monthStart(b.now)
		n := 1
		for key := range b.months {
			m, _ := time.ParseInLocation(revMonth, key, availabilityIST)
			n = max(n, 12*(start.Year()-m.Year())+int(start.Month()-m.Month())+1)
		}
		lo, hi := bounds(n)
		for i := lo; i < hi; i++ {
			m := start.AddDate(0, -i, 0)
			t := b.months[m.Format(revMonth)]
			prev := b.months[m.AddDate(0, -1, 0).Format(revMonth)]
			growth := "—"
			if prev.sum > 0 {
				growth = fmt.Sprintf("%+.2f%%", 100*float64(t.sum-prev.sum)/float64(prev.sum))
			}
			label := m.Format("Jan 2006")
			text += fmt.Sprintf("\n%s · %d · %s · %s", label, t.count, amountLabel(t.sum), growth)
			row(revButton{Text: label, CallbackData: "rev|home|" + m.Format(revMonth) + "|0|0"})
		}
	case "subs", "top", "find":
		text = map[string]string{"subs": "👥 Subscribers · " + title, "top": "🏆 Top 10 · All time", "find": "🔍 Matches · All time"}[b.view]
		ids := b.ids(b.view, query)
		lo, hi := bounds(len(ids))
		for i := lo; i < hi; i++ {
			id := ids[i]
			m := b.people[id]
			total := m.all
			if b.view == "subs" {
				total = m.month
			}
			name := strconv.FormatInt(id, 10)
			if m.username != "" {
				name = "@" + m.username
			}
			row(b.button(fmt.Sprintf("%d. %s · %s (%d)", i+1, name, amountLabel(total.sum), total.count), "user", 0, id))
		}
		row(btn("🔍 Search user", "search"))
	case "tx", "user":
		text = "🧾 Transactions · " + title + " · IST"
		if b.view == "user" {
			m := b.people[b.user]
			if m == nil {
				text = "No recorded payments."
				break
			}
			name := strconv.FormatInt(b.user, 10)
			if m.username != "" {
				name = "@" + m.username + " · " + name
			}
			status := "Inactive"
			if expiry.After(b.now) {
				status = "Active"
			}
			if !expiry.IsZero() {
				status += " · " + premiumExpiryText(expiry)
			}
			text = fmt.Sprintf("👤 %s\n%s\nTotal paid %s · %d payments\n\nPayment history · IST", name, status, amountLabel(m.all.sum), m.all.count)
			row(customerChatButton(b.user, ""), btn("👥 Subscribers", "subs"))
		}
		lo, hi := bounds(len(b.rows))
		for i := lo; i < hi; i++ {
			p := b.rows[len(b.rows)-1-i]
			line := fmt.Sprintf("%s · %s · %dd", p.Time.Format("02 Jan 06 15:04"), amountLabel(p.Paise), p.Days)
			if b.view == "tx" {
				text += fmt.Sprintf("\n%d. %d · %s", i+1, p.User, line)
				row(b.button(fmt.Sprintf("%d. View subscriber %d", i+1, p.User), "user", 0, p.User))
			} else {
				text += "\n" + line
			}
		}
	}
	if b.view != "home" {
		row(btn("◀ Revenue · "+title, "home"))
	}
	return text, gotgbot.InlineKeyboardMarkup{InlineKeyboard: keys}
}

func approvalRevenue(user int64) string {
	now := time.Now().In(availabilityIST)
	ctx, cancel := context.WithTimeout(_app.Ctx, 4*time.Second)
	defer cancel()
	t, err := _app.DB.ApprovalTotals(ctx, user, time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, availabilityIST), monthStart(now))
	if err != nil {
		return "\nRevenue temporarily unavailable. Check /revenue."
	}
	return fmt.Sprintf("\n\nToday %s · This month %s\nCustomer lifetime %s", amountLabel(t.Today), amountLabel(t.Month), amountLabel(t.Lifetime))
}
func isRevenueSearch(m *gotgbot.Message) bool {
	return m != nil && m.Chat.Type == "private" && m.From != nil && m.ReplyToMessage != nil && m.ReplyToMessage.Text == revSearch && !strings.HasPrefix(m.Text, "/")
}

var revenueData = regexp.MustCompile(`^rev\|(home|subs|user|tx|plans|top|search|csv|months)\|(now|[0-9]{6})\|([0-9]{1,7})\|([0-9]{1,18})$`)

func revenueHandler(bot *gotgbot.Bot, ctx *ext.Context) error {
	if ctx.EffectiveChat == nil || ctx.EffectiveUser == nil || ctx.EffectiveChat.Type != "private" || ctx.EffectiveChat.Id != ctx.EffectiveUser.Id || !containsI64(_app.Admins, ctx.EffectiveUser.Id) {
		return nil
	}
	admin := ctx.EffectiveChat.Id
	now := time.Now()
	month := monthStart(now)
	view, query := "home", ""
	var user int64
	page := 0
	cb := ctx.CallbackQuery
	if cb != nil {
		_, _ = cb.Answer(bot, nil)
		p := revenueData.FindStringSubmatch(cb.Data)
		if cb.Message == nil || len(p) != 5 {
			return nil
		}
		view = p[1]
		if p[2] != "now" {
			m, e := time.ParseInLocation(revMonth, p[2], availabilityIST)
			if e != nil || m.After(month) || m.Year() < 2000 {
				return nil
			}
			month = m
		}
		page, _ = strconv.Atoi(p[3])
		user, _ = strconv.ParseInt(p[4], 10, 64)
	} else if isRevenueSearch(ctx.Message) {
		view = "find"
		query = ctx.Message.Text
	} else if args := ctx.Args(); len(args) > 1 {
		view = "find"
		query = args[1]
	}
	if view == "search" {
		_, err := bot.SendMessage(admin, revSearch, &gotgbot.SendMessageOpts{ReplyMarkup: gotgbot.ForceReply{ForceReply: true}})
		return err
	}
	if view == "find" {
		query = strings.TrimPrefix(strings.TrimSpace(query), "@")
		if !validHandle.MatchString(query) {
			return paymentNotice(bot, admin, "Try /revenue followed by a Telegram ID or @username.")
		}
	}
	work, cancel := context.WithTimeout(_app.Ctx, 15*time.Second)
	defer cancel()
	b := newBook(now, month, view, user)
	if err := _app.DB.WalkPayments(work, b.add); err != nil {
		return paymentNotice(bot, admin, "Revenue temporarily unavailable. Retry /revenue.")
	}
	if view == "csv" {
		data, err := b.export()
		if err != nil {
			return err
		}
		_, err = bot.SendDocument(admin, gotgbot.InputFileByReader("revenue-"+month.Format("2006-01")+".csv", bytes.NewReader(data)), &gotgbot.SendDocumentOpts{Caption: fmt.Sprintf("%d approved payments · IST", len(b.rows)), ProtectContent: true})
		return err
	}
	var expiry time.Time
	if view == "user" {
		var err error
		expiry, err = _app.DB.PremiumExpiry(work, user)
		if err != nil {
			return paymentNotice(bot, admin, "Could not load membership. Please retry.")
		}
	}
	text, keys := b.render(page, query, expiry)
	if cb != nil {
		_, _, err := bot.EditMessageText(text, &gotgbot.EditMessageTextOpts{ChatId: admin, MessageId: cb.Message.GetMessageId(), ReplyMarkup: keys})
		if err != nil && strings.Contains(err.Error(), "message is not modified") {
			return nil
		}
		return err
	}
	_, err := bot.SendMessage(admin, text, &gotgbot.SendMessageOpts{ReplyMarkup: keys, ProtectContent: true})
	return err
}
func reportMonth(now time.Time) (time.Time, bool) {
	t := now.In(availabilityIST)
	return monthStart(t).AddDate(0, -1, 0), t.Day() == 1 && t.Hour() >= 9
}
func runRevenueReports(ctx context.Context, bot *gotgbot.Bot) {
	setup, cancel := context.WithTimeout(ctx, 30*time.Second)
	if err := _app.DB.EnsureRevenueIndex(setup); err != nil {
		_app.Log.Warn("revenue index unavailable", zap.Error(err))
	}
	cancel()
	var finished time.Time
	ticker := time.NewTicker(time.Minute)
	defer ticker.Stop()
	for {
		now := time.Now()
		if month, due := reportMonth(now); due && !month.Equal(finished) {
			if deliverRevenueReports(ctx, bot, now, month) {
				finished = month
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}
func deliverRevenueReports(ctx context.Context, bot *gotgbot.Bot, now, month time.Time) bool {
	work, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	b := newBook(now, month, "home", 0)
	if err := _app.DB.WalkPayments(work, b.add); err != nil {
		_app.Log.Warn("monthly revenue lookup failed", zap.Error(err))
		return false
	}
	text, keys := b.render(0, "", time.Time{})
	ok := true
	for _, id := range _app.Admins {
		if id <= 0 {
			continue
		}
		claimed, err := _app.DB.ClaimRevenueReport(work, id, month.Format(revMonth))
		if err != nil {
			ok = false
			continue
		}
		if !claimed {
			continue
		}
		if _, err := bot.SendMessage(id, text, &gotgbot.SendMessageOpts{ReplyMarkup: keys, ProtectContent: true}); err != nil {
			_app.Log.Warn("monthly revenue delivery failed", zap.Int64("admin_id", id))
		}
	}
	return ok
}
