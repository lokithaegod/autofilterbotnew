package core

import (
	"context"
	"errors"
	"fmt"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	driver "go.mongodb.org/mongo-driver/mongo"
	"go.uber.org/zap"
)

var unwantedRequest = regexp.MustCompile(`(?i)^(asdf[a-z]*|qwert[a-z]*|zxcv[a-z]*|abcd[a-z]*|hi+|hey+|hello+|help|start|stop|test|ok+|thanks?|thank you|please|movie[s]?|series|link|file[s]?|send|download|good (morning|evening|night)|[._ ]+)$|https?[:/]|www\.|t\.me/|[@/]|\b[a-z0-9.-]+\.(com|net|org|in)\b|[0-9]{8,}`)

func requestQuery(raw string, s movieSearch, alias aliasLookup) (mongo.RequestTitle, bool) {
	title := normalizeTitleAlias(s.title)
	if len(title) < 2 || len(title) > 100 || len(strings.Fields(title)) > 15 || unwantedRequest.MatchString(raw) || unwantedRequest.MatchString(title) {
		return mongo.RequestTitle{}, false
	}
	repeated, letters := 0, 0
	var prev rune
	for _, ch := range title {
		if ch >= 'a' && ch <= 'z' {
			letters++
		}
		if ch == prev {
			repeated++
		} else {
			repeated = 1
		}
		if repeated >= 5 {
			return mongo.RequestTitle{}, false
		}
		prev = ch
	}
	if letters == 0 && (len(title) > 4 || strings.ContainsAny(title, "_ ")) {
		return mongo.RequestTitle{}, false
	}
	if len(title) > 5 && !strings.ContainsAny(title, "aeiouy 0123456789") {
		return mongo.RequestTitle{}, false
	}
	if alt, err := resolveTitleAlias(title, alias.forYear(s.year)); err != nil {
		return mongo.RequestTitle{}, false
	} else if alt != "" {
		title = normalizeTitleAlias(alt)
	}
	if title == "" {
		return mongo.RequestTitle{}, false
	}
	return mongo.RequestTitle{Title: title, Year: s.year, Audio: s.audio}, true
}

func requestDay(now time.Time) time.Time {
	t := now.In(availabilityIST)
	return time.Date(t.Year(), t.Month(), t.Day(), 0, 0, 0, 0, availabilityIST)
}

// Recheck unfiltered availability for /find, since a quality or size filter
// alone can exclude every file of a title that is already indexed.
func trackAdvancedMiss(m *gotgbot.Message, f mongo.CatalogFilter) {
	if f.Query == "" || f.Type != "" && f.Type != "video" {
		return
	}
	ctx, cancel := context.WithTimeout(_app.Ctx, 3*time.Second)
	defer cancel()
	q := mongo.RequestTitle{Title: normalizeTitleAlias(f.Query), Year: f.Year, Audio: f.Language}
	if q.Title == "" {
		return
	}
	found, err := requestAvailable(ctx, q)
	if err != nil || found {
		return
	}
	copyMessage := *m
	copyMessage.Text = f.Query
	trackMissingRequest(&copyMessage, movieSearch{title: q.Title, year: q.Year, audio: q.Audio})
}

func trackMissingRequest(m *gotgbot.Message, s movieSearch) {
	if m == nil || m.From == nil || m.From.IsBot || m.SenderChat != nil || m.ForwardOrigin != nil {
		return
	}
	ctx, cancel := context.WithTimeout(_app.Ctx, 2*time.Second)
	defer cancel()
	q, ok := requestQuery(m.Text, s, lookupTitleAlias(ctx))
	if !ok {
		return
	}
	now := time.Now()
	source := discussionSources.accepts(m, now)
	if err := _app.DB.RecordScopedMiss(ctx, q, m.From.Id, requestDay(now), now, source); err != nil {
		_app.Log.Warn("request count unavailable", zap.Error(err))
	}
}

func requestLabel(q mongo.RequestTitle) string {
	return availabilityLabel(mongo.AvailabilityAlert{Title: q.Title, Year: q.Year, Audio: q.Audio})
}

// Use the same title, episode, year and audio checks as the normal search.
// Never mark a request complete on a suggestion or a database error.
func requestAvailable(ctx context.Context, q mongo.RequestTitle) (bool, error) {
	found, err := searchTitleVariants(q.Title, func(title string) ([]autofilter.Files, error) {
		cur, e := _app.DB.SearchMovieCandidates(ctx, title, q.Year, q.Audio != "")
		if e != nil {
			return nil, e
		}
		defer cur.Close(ctx)
		rows, err := collectSearchFiles(ctx, cur, 1, 1, q.Audio, _app.DB.FindTamilDubCaptionTags, false)
		if err != nil || len(rows) > 0 {
			return rows, err
		}
		premium, err := _app.DB.SearchPremiumFiles(ctx, title, q.Year, 500)
		if err != nil {
			return nil, err
		}
		defer premium.Close(ctx)
		return collectSearchFiles(ctx, premium, 1, 1, q.Audio, _app.DB.FindTamilDubCaptionTags, false)
	}, lookupTitleAlias(ctx).forYear(q.Year))
	return len(found) > 0, err
}

func checkRequest(ctx context.Context, q mongo.RequestTitle) (bool, error) {
	found, err := requestAvailable(ctx, q)
	if err == nil && found && q.Status == mongo.Pending {
		_, err = _app.DB.SetRequestStatus(ctx, q.ID, mongo.Pending, mongo.Fulfilled, time.Now())
	}
	return found, err
}

func demandLevel(users int) int {
	for _, n := range []int{500, 250, 100, 50} {
		if users >= n {
			return n
		}
	}
	return 0
}

func sendRequestDemand(ctx context.Context, bot *gotgbot.Bot, day time.Time) error {
	rows, err := _app.DB.DemandCandidates(ctx)
	if err != nil {
		return err
	}
	for _, q := range rows {
		report, err := _app.DB.RequestStats(ctx, day.AddDate(0, 0, -29), day.AddDate(0, 0, 1), q.ID)
		if err != nil {
			return err
		}
		level := demandLevel(report.Users)
		if level > q.Alerted {
			today, err := _app.DB.RequestStats(ctx, day, day.AddDate(0, 0, 1), q.ID)
			if err != nil {
				return err
			}
			yesterday, err := _app.DB.RequestStats(ctx, day.AddDate(0, 0, -1), day, q.ID)
			if err != nil {
				return err
			}
			trend := fmt.Sprintf("Today: %d · Yesterday: %d", today.Users, yesterday.Users)
			if yesterday.Users > 0 {
				trend += fmt.Sprintf(" (%+.0f%%)", 100*float64(today.Users-yesterday.Users)/float64(yesterday.Users))
			}
			claimed, err := _app.DB.ClaimDemand(ctx, q.ID, level)
			if err != nil {
				return err
			}
			if claimed {
				for _, admin := range _app.Admins {
					if admin <= 0 {
						continue
					}
					text := fmt.Sprintf("🔥 High demand · %d+ requesters\n%s\n%d unique users in 30 days · Pending", level, requestLabel(q), report.Users) + "\n" + trend
					_, e := bot.SendMessageWithContext(ctx, admin, text, &gotgbot.SendMessageOpts{ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{{Text: "View request", CallbackData: "rq|view|30|all|0|" + q.ID}}}}})
					if e != nil {
						_app.Log.Warn("request milestone delivery failed")
					}
				}
			}
		}
		if err = _app.DB.DemandChecked(ctx, q); err != nil {
			return err
		}
	}
	return nil
}

func runRequestDashboard(ctx context.Context, bot *gotgbot.Bot) {
	setup, cancel := context.WithTimeout(ctx, 20*time.Second)
	err := _app.DB.EnsureRequestIndexes(setup)
	cancel()
	if err != nil {
		_app.Log.Warn("request index setup failed", zap.Error(err))
	}
	if os.Getenv("PROSEARCH_ENABLED") == "true" {
		go runGroupImports(ctx, bot, importProSearch)
	}
	ticker := time.NewTicker(15 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case now := <-ticker.C:
			day := requestDay(now)
			cycle, stop := context.WithTimeout(ctx, 12*time.Second)
			if err := sendRequestDemand(cycle, bot, day); err != nil {
				_app.Log.Warn("request milestones unavailable", zap.Error(err))
			}
			for i := 0; i < 3 && cycle.Err() == nil; i++ {
				q, err := _app.DB.NextRequest(cycle, now, day.AddDate(0, 0, -29))
				if errors.Is(err, driver.ErrNoDocuments) {
					break
				}
				if err != nil {
					_app.Log.Warn("request queue unavailable", zap.Error(err))
					break
				}
				if _, err = checkRequest(cycle, q); err != nil {
					_app.Log.Warn("request check deferred", zap.Error(err))
				}
			}
			stop()
		}
	}
}

// Recheck the local catalog immediately before a provider lookup. Hand off
// only validated search fields, never the original Telegram message.
func lookupGroupMiss(ctx context.Context, q mongo.RequestTitle, check func(context.Context, mongo.RequestTitle) (bool, error), lookup func(context.Context, string, string, string) error) error {
	if q.Status != mongo.Pending || q.Title == "" || unwantedRequest.MatchString(q.Title) {
		return nil
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	found, err := check(ctx, q)
	if err != nil || found {
		return err
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	return lookup(ctx, q.Title, q.Year, q.Audio)
}
