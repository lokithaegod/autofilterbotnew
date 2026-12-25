package core

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"net/url"
	"strings"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

func parseAliasPair(arg string) (string, string, bool) {
	left, right, ok := strings.Cut(arg, "|")
	alias, title := normalizeTitleAlias(left), normalizeTitleAlias(right)
	_, a := splitTitleAliasQuery(alias)
	_, b := splitTitleAliasQuery(title)
	return alias, title, ok && !strings.Contains(right, "|") && len(alias) >= 2 && len(title) >= 2 && len(alias) <= 100 && len(title) <= 100 && alias != title && a == "" && b == ""
}

func requestGoogle(q mongo.RequestTitle) inlineButton {
	query := strings.Join(strings.Fields(q.Title+" "+q.Year+" movie series alternate titles"), " ")
	return inlineButton{Text: "🌐 Google", Url: "https://www.google.com/search?q=" + url.QueryEscape(query)}
}

// Only the opaque key travels in Telegram callback data. Approval requires
// a preview owned by the same private admin and consumes it once.
type requestDraft struct {
	user                         int64
	view                         requestView
	alias, target, before, stage string
	expires                      time.Time
}

var requestDrafts = struct {
	sync.Mutex
	items map[string]requestDraft
}{items: make(map[string]requestDraft)}

func (d requestDraft) save(stage string) string {
	var b [12]byte
	rand.Read(b[:])
	token := hex.EncodeToString(b[:])
	requestDrafts.Lock()
	defer requestDrafts.Unlock()
	now := time.Now()
	for k, v := range requestDrafts.items {
		if !now.Before(v.expires) {
			delete(requestDrafts.items, k)
		}
	}
	d.stage = stage
	d.expires = now.Add(15 * time.Minute)
	requestDrafts.items[token] = d
	return token
}

func takeDraft(token string, user int64, op string) (requestDraft, bool) {
	requestDrafts.Lock()
	defer requestDrafts.Unlock()
	d, ok := requestDrafts.items[token]
	if !ok || d.user != user || !time.Now().Before(d.expires) {
		return requestDraft{}, false
	}
	if op != d.stage && !((op == "edit" || op == "cancel") && d.stage == "approve") {
		return requestDraft{}, false
	}
	if d.stage != "edit" {
		delete(requestDrafts.items, token)
	}
	return d, true
}

func (v requestView) aliasPanel(ctx context.Context, user int64) (string, requestKeys, error) {
	q, err := _app.DB.RequestByID(ctx, v.id)
	if err != nil {
		return "", nil, err
	}
	base, _ := splitTitleAliasQuery(q.Title)
	current, err := _app.DB.FindTitleAlias(ctx, base)
	if err != nil {
		return "", nil, err
	}
	titles, indexErr := suggestionTitles()
	targets := []string{}
	seen := map[string]bool{base: true, "": true}
	add := func(t string) {
		_, t, valid := parseAliasPair(base + "|" + t)
		if valid && !seen[t] {
			seen[t] = true
			targets = append(targets, t)
		}
	}
	add(current)
	add(ideaTarget(base, titles))
	for _, t := range rankSuggestions(base, titles) {
		add(t.Normal)
	}
	related, err := _app.DB.RelatedTitleAliases(ctx, base, targets)
	if err != nil {
		return "", nil, err
	}
	text := "🔗 Requested · " + strings.TrimSpace(q.Title+" "+q.Year+" "+q.Audio) + "\nSaved aliases"
	if len(related) == 0 && current == "" {
		text += " · none found"
	}
	if current != "" {
		text += "\n" + base + " → " + current
	}
	for _, r := range related {
		if r.Alias != base {
			text += "\n" + r.Alias + " → " + r.Title
		}
		add(r.Title)
	}
	if indexErr != nil {
		text += "\nIndex suggestions unavailable."
	}
	text += "\n\nChoose a title to preview or enter your own. Approval changes searches for everyone."
	d := requestDraft{user: user, view: v, alias: base, target: current}
	keys := requestKeys{{requestGoogle(q), v.btn("✏️ Add / Edit", "edit", d.save("edit"))}}
	for _, target := range targets {
		if target == current {
			continue
		}
		d.target = target
		keys = append(keys, []inlineButton{v.btn(shortText("→ "+target, 60), "pick", d.save("pick"))})
	}
	for _, r := range related {
		if r.Alias == base {
			continue
		}
		d.alias, d.target = r.Alias, r.Title
		keys = append(keys, []inlineButton{v.btn(shortText("✏️ Edit "+r.Alias, 60), "edit", d.save("edit"))})
	}
	keys = append(keys, []inlineButton{v.btn("‹ Request", "view", q.ID), v.btn("‹ List", "list", "")})
	return text, keys, nil
}

func (d requestDraft) back() requestKeys {
	return requestKeys{{d.view.btn("‹ Related aliases", "alias", d.view.id), d.view.btn("‹ List", "list", "")}}
}

func (d requestDraft) preview(ctx context.Context) (string, requestKeys, error) {
	q, err := _app.DB.RequestByID(ctx, d.view.id)
	if err != nil {
		return "", nil, err
	}
	d.before, err = _app.DB.FindTitleAlias(ctx, d.alias)
	if err != nil {
		return "", nil, err
	}
	if d.before == d.target {
		return "Already saved · " + d.alias + " → " + d.target, d.back(), nil
	}
	_, suffix := splitTitleAliasQuery(q.Title)
	result, err := indexedPages(ctx, movieSearch{title: d.target + suffix, year: q.Year, audio: q.Audio})
	if err != nil {
		return "", nil, err
	}
	text := "Review global alias\nRequest · " + strings.TrimSpace(q.Title+" "+q.Year+" "+q.Audio)
	if d.before != "" {
		text += "\nReplace · " + d.alias + " → " + d.before
	}
	text += "\nNew · " + d.alias + " → " + d.target
	hits := searchCount(result.Files) + searchCount(result.PremiumFiles)
	text += fmt.Sprintf("\nIndexed matches with request filters · %d", hits)
	label := "✅ Approve"
	if hits == 0 {
		text += "\n⚠️ No match. Searches can fall back to the original name."
		label = "Approve with 0 matches"
	}
	token := d.save("approve")
	v := d.view
	return text, requestKeys{{v.btn(label, "approve", token)}, {v.btn("✏️ Edit", "edit", token), v.btn("Cancel", "cancel", token)}}, nil
}

const editIntro = "Reply with the indexed title, or send alternate name | indexed title."
const expiredDraft = "Review expired or already used. Reopen /requests."

func (v requestView) reviewAlias(ctx context.Context, bot *gotgbot.Bot, user int64) (string, requestKeys, error) {
	d, ok := takeDraft(v.id, user, v.action)
	if !ok {
		_, err := bot.SendMessage(user, expiredDraft, nil)
		return "", nil, err
	}
	switch v.action {
	case "pick":
		return d.preview(ctx)
	case "edit":
		prompt := editIntro + "\n" + d.alias + " | " + d.target + "\nTitle only, without season or episode. No changes until approval.\nRef " + d.save("reply")
		_, err := bot.SendMessage(user, prompt, &gotgbot.SendMessageOpts{ReplyMarkup: gotgbot.ForceReply{ForceReply: true}})
		return "", nil, err
	case "approve":
		changed, err := _app.DB.ApproveTitleAlias(ctx, d.alias, d.before, d.target)
		if err != nil {
			return "", nil, err
		}
		if !changed {
			return "Alias has changed. Review again before saving.", d.back(), nil
		}
		return "✅ Saved · " + d.alias + " → " + d.target + "\nRequest status unchanged.", d.back(), nil
	}
	return "Cancelled. No changes saved.", d.back(), nil
}

func aliasEditReply(bot *gotgbot.Bot, m *gotgbot.Message) (bool, error) {
	p := m.ReplyToMessage
	if p == nil || p.From == nil || p.From.Id != bot.Id || !strings.HasPrefix(p.Text, editIntro+"\n") ||
		m.Chat.Type != "private" || m.From == nil || m.Chat.Id != m.From.Id || !containsI64(_app.Admins, m.From.Id) {
		return false, nil
	}
	user := m.From.Id
	_, token, _ := strings.Cut(p.Text, "\nRef ")
	d, ok := takeDraft(token, user, "reply")
	if !ok {
		return true, sendPanel(bot, user, expiredDraft, nil)
	}
	arg := m.Text
	if !strings.Contains(arg, "|") {
		arg = d.alias + "|" + arg
	}
	d.alias, d.target, ok = parseAliasPair(arg)
	if !ok {
		return true, sendPanel(bot, user, "Use two different titles, 2–100 bytes each, without season or episode numbers.", d.back())
	}
	ctx, cancel := context.WithTimeout(_app.Ctx, 20*time.Second)
	defer cancel()
	text, keys, err := d.preview(ctx)
	if err != nil {
		return true, sendPanel(bot, user, "Could not check this title. Try again.", d.back())
	}
	return true, sendPanel(bot, user, text, keys)
}
