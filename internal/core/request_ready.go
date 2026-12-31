package core

import (
	"context"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/captiontags"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

func requestOwner(m *gotgbot.Message) int64 {
	if m == nil || m.From == nil || m.From.IsBot || m.From.Id <= 0 || m.SenderChat != nil || m.ForwardOrigin != nil {
		return 0
	}
	return m.From.Id
}

func watchImport(ctx context.Context, owner int64, q mongo.RequestTitle) {
	if owner <= 0 {
		return
	}
	a := mongo.AvailabilityAlert{UserID: owner, Title: q.Title, Year: q.Year, Audio: q.Audio}
	if err := _app.DB.WatchImport(ctx, a, newImportPlan(q.Title, q.Year, q.Audio).title, time.Now()); err != nil {
		_app.Log.Warn("import requester registration failed")
	}
}

var readyWake = make(chan struct{}, 1)

func indexedTitles(name string) []string {
	parts := strings.Fields(words(autofilter.ButtonTitle(name)))
	titles := make([]string, 0, 16)
	for i := 1; i <= min(15, len(parts)); i++ {
		titles = append(titles, strings.Join(parts[:i], " "))
	}
	if t, _, _, ok := autofilter.EpisodeInfo(name); ok {
		titles = append(titles, t, releaseTail.ReplaceAllString(t, ""))
	}
	return titles
}

func requestedMedia(a mongo.AvailabilityAlert, f *model.File) bool {
	if f == nil || f.Hidden || f.ChatId == model.PremiumChannelID || f.UniqueId == "" || f.FileSize <= 0 {
		return false
	}
	p := newImportPlan(a.Title, a.Year, a.Audio)
	name := f.OriginalFileName
	if !captiontags.IsVideoUpload(name, f.FileType == model.FileTypeVideo) || (a.Audio != "" && !detectedAudio(*f, false)[a.Audio]) {
		return false
	}
	if key, _ := p.tvKey(name); key != "" {
		return true
	}
	if p.episode != 0 || p.season != 0 || autofilter.IsEpisode(name) || standaloneEpisode.MatchString(name) {
		return false
	}
	key := p.movieSizeIdentity(name, f.FileSize)
	return key != "" && (a.Year == "" || strings.HasPrefix(key, a.Year+"|"))
}

func wakeReady() {
	select {
	case readyWake <- struct{}{}:
	default:
	}
}

func indexedRequestFile(f *model.File) {
	if f.UniqueId == "" || f.OriginalFileName == "" {
		return
	}
	ctx, cancel := context.WithTimeout(_app.Ctx, 5*time.Second)
	defer cancel()
	count, err := _app.DB.ReadyImports(ctx, indexedTitles(f.OriginalFileName), f.UniqueId, func(a mongo.AvailabilityAlert) bool { return requestedMedia(a, f) })
	if err != nil {
		_app.Log.Warn("indexed request matching failed")
		return
	}
	if count > 0 {
		wakeReady()
	}
}

func readyMessage(a mongo.AvailabilityAlert, f *model.File, username string, short bool) (string, [][]gotgbot.InlineKeyboardButton) {
	token := autofilter.URLData{FileUniqueId: f.UniqueId, ChatId: a.UserID, HasShortener: short}.Encode()
	msg := "✅ Your request is ready!\n\n🎬 " + availabilityLabel(a) + "\n📁 " + autofilter.ButtonTitle(f.OriginalFileName) + " · " + functions.FileSizeToString(f.FileSize)
	return msg, [][]gotgbot.InlineKeyboardButton{{{Text: "📥 Download", Style: "success", Url: "https://t.me/" + username + "?start=" + token}}}
}
