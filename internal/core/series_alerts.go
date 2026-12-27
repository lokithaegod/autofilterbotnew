package core

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.uber.org/zap"
)

func sendPanel(bot *gotgbot.Bot, id int64, text string, rows inlineRows) error {
	opts := &gotgbot.SendMessageOpts{}
	if len(rows) > 0 {
		opts.ReplyMarkup = gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows}
	}
	_, err := bot.SendMessage(id, shortText(text, 3900), opts)
	return err
}

// Use the same visibility, year and language rules as ordinary search.
func indexedPages(ctx context.Context, s movieSearch) (*autofilter.SearchResult, error) {
	cur, err := _app.DB.SearchMovieCandidates(ctx, s.title, s.year, s.audio != "")
	if err != nil {
		return nil, err
	}
	defer cur.Close(ctx)
	files, err := collectSearchFiles(ctx, cur, 500, 20, s.audio, _app.DB.FindTamilDubCaptionTags, false)
	if err != nil {
		return nil, err
	}
	premium, err := premiumSearchPages(ctx, s, 20)
	return &autofilter.SearchResult{Files: files, PremiumFiles: premium}, err
}

func episodeSnapshot(ctx context.Context, title string) ([]string, error) {
	r, err := indexedPages(ctx, movieSearch{title: title})
	if err != nil {
		return nil, err
	}
	var codes []string
	for _, g := range seriesGroups(r) {
		if g.title == title {
			for e := range g.episodes {
				codes = append(codes, fmt.Sprintf("S%02dE%02d", g.number, e))
			}
		}
	}
	slices.Sort(codes)
	return codes, nil
}

func unseenEpisodes(now, seen []string) []string {
	known := map[string]bool{}
	for _, v := range seen {
		known[v] = true
	}
	var fresh []string
	for _, v := range now {
		if !known[v] {
			fresh = append(fresh, v)
			known[v] = true
		}
	}
	return fresh
}

func followSeries(bot *gotgbot.Bot, user int64, title string) error {
	ctx, cancel := context.WithTimeout(_app.Ctx, 15*time.Second)
	defer cancel()
	blocked, err := _app.DB.IsUserBlocked(user)
	if err != nil || blocked || title == "" || len(title) > 100 {
		return sendPanel(bot, user, "Unable to follow this series.", nil)
	}
	list, err := _app.DB.UserSeries(ctx, user)
	if err != nil {
		return sendPanel(bot, user, "Could not read your watchlist. Try again.", nil)
	}
	for _, f := range list {
		if f.Title == title {
			return sendPanel(bot, user, "Already following "+title+". Manage alerts in /myprofile.", nil)
		}
	}
	if len(list) >= 20 {
		return sendPanel(bot, user, "Watchlist full. Remove a series in /myprofile first.", nil)
	}
	codes, err := episodeSnapshot(ctx, title)
	if err != nil || len(codes) == 0 {
		return sendPanel(bot, user, "No numbered episodes found. Search the show and tap Follow series.", nil)
	}
	added, err := _app.DB.FollowSeries(ctx, user, title, codes)
	if err != nil {
		return sendPanel(bot, user, "Could not save your subscription. Please retry.", nil)
	}
	if !added {
		return sendPanel(bot, user, "Already following "+title, nil)
	}
	return sendPanel(bot, user, "🔔 Following "+title+"\nI'll notify you about newly indexed episodes. Manage alerts in /myprofile.", nil)
}

func profilePanel(ctx context.Context, user int64) (string, inlineRows, error) {
	list, err := _app.DB.UserSeries(ctx, user)
	if err != nil {
		return "", nil, err
	}
	alerts, err := _app.DB.AvailabilityAlerts(ctx, user, 100)
	if err != nil {
		return "", nil, err
	}
	start, expiry, err := _app.DB.PremiumTerm(ctx, user)
	if err != nil {
		return "", nil, err
	}
	status := "Free member · /donate"
	if expiry.After(time.Now()) {
		status = premiumTermText(start, expiry, time.Now())
	} else if !expiry.IsZero() {
		status = "Membership expired " + requestTime(expiry) + " IST · /donate"
	}
	active := 0
	rows := inlineRows{{renewButton()}}
	for _, f := range list {
		mode, label := "mute", "🔔 Mute"
		if f.Muted {
			mode, label = "resume", "🔕 Resume"
		} else {
			active++
		}
		suffix := "|" + f.ID.Hex()
		rows = append(rows, []inlineButton{action("📺 "+shortText(f.Title, 42), "ignore")}, []inlineButton{action(label, "watch|"+mode+suffix), action("Unfollow", "watch|remove"+suffix)})
	}
	return fmt.Sprintf("👤 My profile · %d\n%s\n\nWatchlist · %d series · %d active\nOne-time alerts · %d · /alerts\n\nUse /follow followed by the series title. Resume includes episodes indexed while muted.", user, status, len(list), active, len(alerts)), rows, nil
}

func seriesProfile(bot *gotgbot.Bot, ctx *ext.Context) error {
	if ctx.EffectiveChat == nil || ctx.EffectiveChat.Type != "private" {
		return nil
	}
	user := ctx.EffectiveChat.Id
	work, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
	defer cancel()
	if c := ctx.CallbackQuery; c != nil {
		if c.From.Id != user || c.Message == nil {
			return nil
		}
		a := strings.Split(c.Data, "|")
		if len(a) != 3 || !slices.Contains([]string{"mute", "resume", "remove"}, a[1]) {
			return nil
		}
		id, err := primitive.ObjectIDFromHex(a[2])
		if err != nil {
			return nil
		}
		if err = _app.DB.ChangeSeries(work, user, id, a[1]); err != nil {
			_, _ = c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Update failed. Try again."})
			return err
		}
		_, _ = c.Answer(bot, nil)
	} else if strings.HasPrefix(ctx.Message.Text, "/follow") {
		if !CheckSearchAccess(bot, ctx) {
			return nil
		}
		title := normalizeTitleAlias(commandArgument(ctx.Message.Text))
		if title == "" {
			return sendPanel(bot, user, "Example: /follow The Mentalist", nil)
		}
		candidates, err := titleCandidates(title, lookupTitleAlias(work))
		if err != nil {
			return err
		}
		for _, name := range candidates {
			r, err := indexedPages(work, movieSearch{title: name})
			if err != nil {
				break
			}
			groups := seriesGroups(r)
			if len(groups) == 0 {
				continue
			}
			for _, g := range groups {
				if g.title == name {
					return followSeries(bot, user, name)
				}
			}
			if groups[0].title == groups[len(groups)-1].title {
				return followSeries(bot, user, groups[0].title)
			}
			break
		}
		return sendPanel(bot, user, "Search for the series first and select Follow series under its season.", nil)
	}
	text, rows, err := profilePanel(work, user)
	if err != nil {
		return sendPanel(bot, user, "Profile unavailable. Try again shortly.", nil)
	}
	if c := ctx.CallbackQuery; c != nil {
		opts := &gotgbot.EditMessageTextOpts{}
		if len(rows) > 0 {
			opts.ReplyMarkup = gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows}
		}
		_, _, err = c.Message.EditText(bot, text, opts)
		return err
	}
	return sendPanel(bot, user, text, rows)
}

func runSeriesAlerts(ctx context.Context, bot *gotgbot.Bot) {
	setup, cancel := context.WithTimeout(ctx, 12*time.Second)
	err := _app.DB.EnsureSeriesIndexes(setup)
	cancel()
	if err != nil {
		_app.Log.Warn("series index setup failed", zap.Error(err))
		return
	}
	tick := time.NewTicker(time.Minute)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case now := <-tick.C:
			if !availabilityHours(now) {
				continue
			}
			work, stop := context.WithTimeout(ctx, 45*time.Second)
			if err := checkSeries(work, bot); err != nil {
				_app.Log.Warn("series alert check failed", zap.Error(err))
			}
			stop()
		}
	}
}

func checkSeries(ctx context.Context, bot *gotgbot.Bot) error {
	snapshots := map[string][]string{}
	for i := 0; i < 10 && ctx.Err() == nil && availabilityHours(time.Now()); i++ {
		item, err := _app.DB.ClaimSeries(ctx)
		if err != nil || item.ID.IsZero() {
			return err
		}
		blocked, err := _app.DB.IsUserBlocked(item.User)
		if err != nil || blocked {
			continue
		}
		codes, ok := snapshots[item.Title]
		if !ok {
			codes, err = episodeSnapshot(ctx, item.Title)
			if err != nil {
				return err
			}
			snapshots[item.Title] = codes
		}
		fresh := unseenEpisodes(codes, item.Seen)
		if len(fresh) == 0 {
			continue
		}
		if !availabilityHours(time.Now()) {
			return nil
		}
		claimed, err := _app.DB.MarkEpisodes(ctx, item, fresh)
		if err != nil {
			return err
		}
		if !claimed {
			continue
		}
		label := strings.Join(fresh[:min(12, len(fresh))], ", ")
		if len(fresh) > 12 {
			label += " + " + strconv.Itoa(len(fresh)-12) + " more"
		}
		_, err = bot.SendMessage(item.User, "📺 "+item.Title+" • New episodes\n"+label+"\nSearch the series for available files. /myprofile", nil)
		if err != nil {
			var te *gotgbot.TelegramError
			if errors.As(err, &te) && te.Code == 403 {
				return _app.DB.ChangeSeries(ctx, item.User, item.ID, "mute")
			}
			retry := 10 * time.Minute
			if te != nil && te.ResponseParams != nil {
				retry = max(retry, time.Duration(te.ResponseParams.RetryAfter)*time.Second)
			}
			finish, stop := context.WithTimeout(_app.Ctx, 5*time.Second)
			defer stop()
			return errors.Join(err, _app.DB.RetryEpisodes(finish, item, fresh, retry))
		}
	}
	return nil
}
