package core

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

var importOwner atomic.Int64
var importReady atomic.Bool

// The single import worker owns the current search. Other goroutines only read it.
var currentImport struct {
	sync.Mutex
	title, source string
	posted        int
	skipped       map[string]bool
}

func startImportRun(title string) {
	currentImport.Lock()
	defer currentImport.Unlock()
	currentImport.title = title
	currentImport.source = ""
	currentImport.posted = 0
	currentImport.skipped = map[string]bool{}
}
func setImportSource(s string) {
	currentImport.Lock()
	defer currentImport.Unlock()
	currentImport.source = s
}
func importDuplicate(key string) {
	currentImport.Lock()
	defer currentImport.Unlock()
	if currentImport.skipped != nil {
		currentImport.skipped[key] = true
	}
}
func runOutcome(posted, duplicates int, err error) string {
	_, flood := accountFloodDelay(err)
	switch {
	case flood || errors.Is(err, errImportWait) || errors.Is(err, errImportBusy) || errors.Is(err, context.Canceled):
		return "waiting"
	case err != nil:
		return "failed"
	case posted > 0:
		return "added"
	case duplicates > 0:
		return "existing"
	default:
		return "unmatched"
	}
}
func finishImportRun(parent context.Context, id string, err error) {
	currentImport.Lock()
	posted := currentImport.posted
	n := len(currentImport.skipped)
	event := mongo.ImportEvent{At: time.Now(), Title: currentImport.title, Kind: runOutcome(currentImport.posted, n, err), Duplicates: n}
	currentImport.title = ""
	currentImport.source = ""
	currentImport.skipped = nil
	currentImport.Unlock()
	ctx, stop := context.WithTimeout(context.WithoutCancel(parent), 5*time.Second)
	defer stop()
	if event.Kind != "waiting" && _app.DB.RecordImportEvent(ctx, event) != nil {
		_app.Log.Warn("import history write failed")
	}
	_app.Log.Info(fmt.Sprintf("import check result=%s posted=%d duplicates=%d", event.Kind, posted, n))
	if _app.DB.ImportFinished(ctx, id, event.Kind, event.At) != nil {
		_app.Log.Warn("import retry status unavailable")
	}
}
func storeButton(post int32) gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: "📂 Open file", Url: fmt.Sprintf("https://t.me/%s/%d", proSearchStore, post)}
}
func recordPostedFile(name string, size int64, post int32, tv bool) {
	currentImport.Lock()
	currentImport.posted++
	event := mongo.ImportEvent{At: time.Now(), Name: strings.Join(strings.Fields(name), " "), Size: size, Post: post, Title: currentImport.title, Kind: "movie"}
	currentImport.Unlock()
	if tv {
		event.Kind = "episode"
	}
	ctx, cancel := context.WithTimeout(_app.Ctx, 5*time.Second)
	defer cancel()
	if _app.DB.RecordImportEvent(ctx, event) != nil {
		_app.Log.Warn("import file history write failed")
	}
	id := importOwner.Load()
	s, err := _app.DB.ImportSettings(ctx)
	if id <= 0 || err != nil || s.Muted {
		return
	}
	keys := gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{storeButton(post)}, {impButton("🔕 Turn alerts OFF", "alertmute"), impButton("Dashboard", "alertstatus")}}}
	text := fmt.Sprintf("✅ Posted to Movies Store\n%s\n%s · %s IST", event.Name, functions.FileSizeToString(size), event.At.In(availabilityIST).Format("15:04"))
	if _, err := _app.Bot.SendMessage(id, text, importMessageOptions(keys)); err != nil {
		_app.Log.Warn("import alert delivery failed")
	}
}
func reportCutoff(now time.Time) time.Time {
	return requestDay(now).Add(21 * time.Hour)
}
func runImportReports(ctx context.Context, bot *gotgbot.Bot) {
	setup, stop := context.WithTimeout(ctx, 15*time.Second)
	if _app.DB.EnsureImportActivity(setup) != nil {
		_app.Log.Warn("import history index unavailable")
	}
	stop()
	if len(_app.Admins) == 1 && _app.Admins[0] > 0 {
		importOwner.Store(_app.Admins[0])
	}
	var nextOwnerCheck, done time.Time
	announced := false
	ticker := time.NewTicker(time.Minute)
	defer ticker.Stop()
	for ctx.Err() == nil {
		now := time.Now()
		if importOwner.Load() == 0 && !now.Before(nextOwnerCheck) {
			nextOwnerCheck = now.Add(10 * time.Minute)
			if withImportAccount(ctx, nil) != nil {
				_app.Log.Warn("import report recipient unavailable")
			}
		}
		if importOwner.Load() > 0 && !announced {
			_app.Log.Info("private import dashboard ready with 21:00 IST reports")
			announced = true
			go ownerReleaseTest(ctx, bot, importOwner.Load(), now)
			check, cancel := context.WithTimeout(ctx, 5*time.Second)
			posted, requests, events, err := _app.DB.ImportCounts(check, now.Add(-24*time.Hour))
			cancel()
			if err == nil {
				_app.Log.Info(fmt.Sprintf("import totals 24h posted=%d requests=%d events=%d", posted, requests, events))
			} else {
				_app.Log.Warn("import totals unavailable")
			}
		}
		end := reportCutoff(now)
		if id := importOwner.Load(); id > 0 && !now.Before(end) && !done.Equal(end) {
			if deliverImportReport(ctx, bot, id, end) {
				done = end
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}
func deliverImportReport(parent context.Context, bot *gotgbot.Bot, id int64, end time.Time) bool {
	ctx, cancel := context.WithTimeout(parent, 30*time.Second)
	defer cancel()
	key := "daily-" + end.Format("20060102")
	claimed, err := _app.DB.ClaimImportReport(ctx, key, time.Now())
	if err != nil || !claimed {
		return false
	}
	list, err := _app.DB.ImportEvents(ctx, end.Add(-24*time.Hour), end)
	if err != nil {
		return false
	}
	text, keys := reportView(list, end, 0)
	if _, err = bot.SendMessage(id, text, importMessageOptions(keys)); err != nil {
		_app.Log.Warn("daily import report delivery failed")
		return false
	}
	if _app.DB.FinishImportReport(ctx, key) != nil {
		_app.Log.Warn("daily import report receipt unavailable")
	}
	_app.Log.Info("daily import report sent")
	return true
}
