package core

import (
	"context"
	"errors"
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

// Exercise the normal download link without creating a request or consuming a pending alert.
func testReadyNotification(bot *gotgbot.Bot, m *gotgbot.Message) error {
	id := requestOwner(m)
	if id <= 0 || m.Chat.Type != "private" || m.Chat.Id != id || !containsI64(_app.Admins, id) {
		return nil
	}
	return sendTestFile(_app.Ctx, bot, id)
}

func sendTestFile(parent context.Context, bot *gotgbot.Bot, id int64) error {
	if id <= 0 || !containsI64(_app.Admins, id) {
		return errors.New("invalid preview recipient")
	}
	ctx, cancel := context.WithTimeout(parent, 12*time.Second)
	defer cancel()
	cur, err := _app.DB.CatalogCursor(ctx, mongo.CatalogFilter{Category: "latest"}, 50)
	if err != nil {
		return err
	}
	defer cur.Close(ctx)
	for cur.Next(ctx) {
		var f model.File
		if err := cur.Decode(&f); err != nil {
			return err
		}
		if f.UniqueId == "" || f.Hidden || f.ChatId == model.PremiumChannelID || f.FileSize <= 0 || !captiontags.IsVideoUpload(f.OriginalFileName, f.FileType == model.FileTypeVideo) {
			continue
		}
		if f.OriginalFileName == "" {
			f.OriginalFileName = f.FileName
		}
		a := mongo.AvailabilityAlert{UserID: id, Title: "Private download test"}
		text, keys := readyMessage(a, &f, bot.Username, _app.Config.GetShortener().ApiKey != "")
		_, err := bot.SendMessageWithContext(ctx, id, "🧪 TEST · "+text, &gotgbot.SendMessageOpts{ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: keys}})
		return err
	}
	if err := cur.Err(); err != nil {
		return err
	}
	return errors.New("no recent regular video available for this test")
}
