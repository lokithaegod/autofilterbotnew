package core

import (
	"context"
	"errors"
	"os"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/Jisin0/autofilterbot/pkg/env"
	"github.com/PaulSonOfLars/gotgbot/v2"
	driver "go.mongodb.org/mongo-driver/mongo"
)

const proSearchBot = "ProSearchM11Bot"
const proSearchStore = "moviesstorebotmg"

type linkedDiscussions struct {
	sync.RWMutex
	ids       [2]int64
	refreshed time.Time
}

var discussionSources linkedDiscussions

func (g *linkedDiscussions) replace(ids [2]int64, now time.Time) {
	g.Lock()
	defer g.Unlock()
	g.ids, g.refreshed = ids, now
}
func (g *linkedDiscussions) accepts(m *gotgbot.Message, now time.Time) bool {
	if m == nil || m.From == nil || m.IsAutomaticForward || m.ForwardOrigin != nil || m.Chat.Id >= 0 || (m.Chat.Type != "group" && m.Chat.Type != "supergroup") {
		return false
	}
	// Anonymous group admins post as the discussion itself. Reject other send-as channels.
	if m.SenderChat != nil {
		if m.SenderChat.Id != m.Chat.Id {
			return false
		}
	} else if m.From.IsBot {
		return false
	}
	g.RLock()
	defer g.RUnlock()
	return now.Before(g.refreshed.Add(15*time.Minute)) && slices.Contains(g.ids[:], m.Chat.Id)
}

func resolveDiscussions(bot *gotgbot.Bot) int64 {
	var ids [2]int64
	for i, name := range []string{"Cine_budd_y", "cinebuddy2nd"} {
		chat, err := functions.GetChatFromUsername(bot, name)
		if err == nil && chat != nil && chat.Type == "channel" && strings.EqualFold(chat.Username, name) && chat.LinkedChatId < 0 {
			ids[i] = chat.LinkedChatId
		}
	}
	discussionSources.replace(ids, time.Now())
	if ids == [2]int64{} {
		return 0
	}
	store, err := functions.GetChatFromUsername(bot, proSearchStore)
	if err != nil || store == nil || store.Type != "channel" || !strings.EqualFold(store.Username, proSearchStore) || store.Id == model.PremiumChannelID || !slices.Contains(env.Int64s("FILE_CHANNELS"), store.Id) {
		return 0
	}
	if ids[0] != 0 && ids[1] != 0 {
		_app.Log.Info("group imports ready for both linked channels and indexed store")
	} else {
		_app.Log.Warn("group imports ready for only one linked channel and indexed store")
	}
	return store.Id
}

type movieProvider func(context.Context, int64, string, string, string) error

// Keep remote work off the user-facing search path. A single shared lease
// covers the same title, year and audio across both discussion groups.
func runGroupImports(ctx context.Context, bot *gotgbot.Bot, provider movieProvider) {
	if provider == nil {
		return
	}
	go runImportReports(ctx, bot)
	ticker := time.NewTicker(time.Minute)
	defer ticker.Stop()
	retryRelease := os.Getenv("RENDER_SERVICE_ID") == "srv-dc0r1767bikc73bktnf0" && strings.EqualFold(bot.Username, "AutofilterMGbot") && time.Now().Before(time.Date(2027, 1, 3, 0, 0, 0, 0, time.UTC))
	var refresh time.Time
	var store int64
	for ctx.Err() == nil {
		now := time.Now()
		if !now.Before(refresh) {
			store = resolveDiscussions(bot)
			importReady.Store(store != 0)
			refresh = now.Add(10 * time.Minute)
			if store == 0 {
				_app.Log.Warn("group imports paused: check linked discussions and indexed store")
			}
		}
		if store != 0 {
			cycle, stop := context.WithTimeout(ctx, 45*time.Minute)
			settings, err := _app.DB.ImportSettings(cycle)
			if err == nil && !settings.Paused && !time.Now().Before(telegramLane.deadline(cycle)) {
				if retryRelease {
					scheduled, e := _app.DB.RetryHelloOnce(cycle, now)
					if e == nil {
						retryRelease = false
					}
					if scheduled {
						_app.Log.Info("Hello 2007 retry queued")
					}
				}
				q, claimErr := _app.DB.ClaimImport(cycle, now.Add(-24*time.Hour), now, 47*time.Minute)
				err = claimErr
				if err == nil {
					if q.Title == "hello" && q.Year == "2007" && q.Audio == "" {
						_app.Log.Info("Hello 2007 check started")
					}
					startImportRun(requestLabel(q))
					err = provider(cycle, store, q.Title, q.Year, q.Audio)
					finishImportRun(ctx, q.ID, err)
				}
			}
			stop()
			if err != nil && !errors.Is(err, driver.ErrNoDocuments) {
				_app.Log.Warn("group import deferred")
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

var importSlots = make(chan struct{}, 8)

func queueDiscussion(m *gotgbot.Message, s movieSearch) {
	if autofilter.IsBadQuery(m.Text, m.Entities) || (importNoise.MatchString(s.title) && !functions.YearQualifiedGreeting(s.title, s.year)) {
		return
	}
	select {
	case importSlots <- struct{}{}:
	default:
		return
	}
	owner := requestOwner(m)
	go func(raw string) {
		defer func() { <-importSlots }()
		ctx, cancel := context.WithTimeout(_app.Ctx, 3*time.Second)
		defer cancel()
		q, ok := requestQuery(raw, s, lookupTitleAlias(ctx))
		if ok && importQuery(q.Title, q.Year, q.Audio) != "" {
			watchImport(ctx, owner, q)
			if err := _app.DB.QueueImport(ctx, q, time.Now()); err != nil {
				_app.Log.Warn("discussion import queue unavailable")
			}
		}
	}(m.Text)
}
