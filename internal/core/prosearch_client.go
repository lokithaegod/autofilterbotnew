package core

import (
	"context"
	"errors"
	"os"
	"regexp"
	"strconv"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/captiontags"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/amarnathcjd/gogram/telegram"
)

var providerName = regexp.MustCompile("^[a-z0-9]+(?: [a-z0-9]+)*$")
var movieYearToken = regexp.MustCompile("^(19|20)[0-9]{2}$")
var noProviderMatch = errors.New("no confirmed provider match")

// Require an exact movie title and reject conflicting release years. A short substring
// or the first result in a list is not sufficient evidence of a match.
func matchesImport(name, title, year, audio string) bool {
	if !captiontags.IsVideoUpload(name, false) || autofilter.IsEpisode(name) {
		return false
	}
	p := importPlan{title: title, year: year}
	return !standaloneEpisode.MatchString(name) && p.movieSizeIdentity(name, 1) != "" && (audio == "" || detectedAudio(model.File{FileName: name}, false)[audio])
}

func importQuery(title, year, audio string) string {
	if !providerName.MatchString(title) || len(title) > 100 || (unwantedRequest.MatchString(title) && !functions.YearQualifiedGreeting(title, year)) {
		return ""
	}
	if year != "" {
		if !releaseYear.MatchString(year) {
			return ""
		}
		title += " " + year
	}
	if audio != "" {
		label := captiontags.LanguageLabel(audio)
		if label == "" || captiontags.LanguageCode(label) != audio {
			return ""
		}
		title += " " + label
	}
	return title
}

func importProSearch(ctx context.Context, store int64, title, year, audio string) (err error) {
	query := importQuery(title, year, audio)
	if query == "" || store >= 0 {
		return noProviderMatch
	}
	return withImportAccount(ctx, func(ctx context.Context, client *telegram.Client, id int64) error {
		return fetchImports(ctx, client, id, store, title, year, audio)
	})
}
func withImportAccount(ctx context.Context, work func(context.Context, *telegram.Client, int64) error) (err error) {
	appID, e := strconv.ParseInt(os.Getenv("APP_ID"), 10, 32)
	session, hash := os.Getenv("FORWARD_ACCOUNT_SESSION"), os.Getenv("APP_HASH")
	if e != nil || appID <= 0 || session == "" || hash == "" {
		return errors.New("account unavailable")
	}
	if ok, e := sharedImports.borrow(ctx, func(borrowed context.Context, c *telegram.Client, id int64) error {
		return runImportWork(borrowed, c, id, work)
	}); ok {
		return e
	}
	// Short standalone imports still reserve the account when no transfer exists.
	forwardBatch.Lock()
	if forwardBatch.cancel != nil {
		forwardBatch.Unlock()
		return errImportBusy
	}
	ctx, cancel := context.WithCancel(ctx)
	forwardBatch.cancel = cancel
	forwardBatch.stats = newTransfer(1)
	forwardBatch.copied = 0
	forwardBatch.Unlock()
	defer func() { cancel(); forwardBatch.Lock(); forwardBatch.cancel = nil; forwardBatch.Unlock() }()
	check, stop := context.WithTimeout(ctx, 5*time.Second)
	reserved, e := _app.DB.ImportAccountReserved(check, forwardJobKey(_app.Bot))
	stop()
	if e != nil {
		return e
	}
	if reserved {
		return errImportBusy
	}
	client, e := telegram.NewClient(telegram.ClientConfig{
		AppID: int32(appID), AppHash: hash, StringSession: session, NoUpdates: true, NoPreconnect: true, MemorySession: true, LogLevel: telegram.LogError,
		Cache: telegram.NewCache("", &telegram.CacheConfig{Memory: true, LogLevel: telegram.LogError}),
	})
	if e != nil {
		return e
	}
	defer client.Stop()
	if e = client.Connect(); e != nil {
		return e
	}
	owner, e := client.GetMe()
	if e != nil || owner == nil || owner.Bot || !containsI64(_app.Admins, owner.ID) {
		return errors.New("account owner unavailable")
	}
	return runImportWork(ctx, client, owner.ID, work)
}
func fetchImports(ctx context.Context, client *telegram.Client, ownerID, store int64, title, year, audio string) error {
	until, e := _app.DB.AccountForwardWait(ctx, ownerID)
	if e != nil {
		return e
	}
	if time.Now().Before(until) {
		return errImportWait
	}
	dest, e := laneCall(ctx, &telegramLane, func() (any, error) { return client.ResolveUsername(proSearchStore) })
	if e != nil {
		return e
	}
	channel, ok := dest.(*telegram.Channel)
	if !ok || !channel.Broadcast || -1000000000000-channel.ID != store || (!channel.Creator && (channel.AdminRights == nil || !channel.AdminRights.PostMessages)) {
		return errors.New("store permission unavailable")
	}
	target := &telegram.InputPeerChannel{ChannelID: channel.ID, AccessHash: channel.AccessHash}
	plan := newImportPlan(title, year, audio)
	if e = plan.inventory(ctx); e != nil {
		return e
	}
	for _, provider := range plan.providers() {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		queries := []string{importQuery(plan.title, plan.year, plan.audio)}
		// A year in the provider search can hide undated files. Validate the
		// original request first, then re-check each returned document locally.
		if provider == proSearchBot && plan.year != "" && queries[0] != "" {
			queries = append(queries, plan.title)
		}
		for _, query := range queries {
			if e = plan.search(ctx, client, target, provider, query); e != nil {
				return e
			}
		}
		if plan.posted > 0 || plan.matched {
			break
		}
	}
	return nil
}
