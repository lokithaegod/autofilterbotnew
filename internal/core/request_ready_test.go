package core

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.uber.org/zap"
)

func TestReadyMatch(t *testing.T) {
	a := mongo.AvailabilityAlert{UserID: 101, Title: "the chaser", Year: "2008", Audio: "kor"}
	f := &model.File{FileSize: 5000000, UniqueId: "abc", OriginalFileName: "The.Chaser.2008.Korean.720p.mkv"}
	if !requestedMedia(a, f) {
		t.Fatal("correct file missed")
	}
	_, kb := readyMessage(a, f, "Bot", true)
	b := kb[0][0]
	d, e := autofilter.URLDataFromBase64String(strings.TrimPrefix(b.Url, "https://t.me/Bot?start="))
	if e != nil || d.ChatId != 101 || d.FileUniqueId != "abc" || !d.HasShortener || b.Style != "success" {
		t.Fatal("wrong button", b)
	}
	for _, name := range []string{"The.Chaser.2009.Korean.mkv", "The.Chaser.2008.English.mkv", "The.Chaser.2008.Korean.srt", "The.Chaser.2.2008.Korean.mkv"} {
		f.OriginalFileName = name
		if requestedMedia(a, f) {
			t.Fatal(name)
		}
	}
	a = mongo.AvailabilityAlert{Title: "the mentalist s01e02"}
	f.OriginalFileName = "The.Mentalist.S01E01.720p.mkv"
	if requestedMedia(a, f) {
		t.Fatal("wrong episode")
	}
	f.OriginalFileName = "The.Mentalist.S01E02.720p.mkv"
	if !requestedMedia(a, f) {
		t.Fatal("missing episode")
	}
	f.ChatId = model.PremiumChannelID
	if requestedMedia(a, f) {
		t.Fatal("premium leak")
	}
	if requestOwner(&gotgbot.Message{From: &gotgbot.User{Id: 11}, SenderChat: &gotgbot.Chat{Id: -123}}) != 0 {
		t.Fatal("anonymous recipient")
	}
}

func TestReadyChannel(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("requires isolated mongod")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	defer cancel()
	log := zap.NewNop()
	db, err := mongo.NewClient(ctx, "mongodb://127.0.0.1:27189", log, mongo.NewClientOpts{DatabaseName: "test_ready_" + primitive.NewObjectID().Hex()})
	if err != nil {
		t.Fatal(err)
	}
	defer db.Shutdown()
	if err = db.EnsureAvailabilityIndexes(ctx); err != nil {
		t.Fatal(err)
	}
	calls := make(chan string, 10)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.FormValue("text") == "single" || strings.HasPrefix(r.FormValue("text"), "✅ Sent to") || strings.HasPrefix(r.FormValue("text"), "Use /senduser") || strings.HasPrefix(r.FormValue("text"), "No registered user") || strings.HasSuffix(r.URL.Path, "copyMessage") {
			calls <- r.FormValue("chat_id") + " " + r.FormValue("text")
			fmt.Fprint(w, `{"ok":true,"result":{"message_id":2,"chat":{"id":102,"type":"private"},"date":1}}`)
			return
		}
		if !strings.Contains(r.FormValue("reply_markup"), "success") || !strings.Contains(r.FormValue("text"), "Your request is ready") {
			t.Error("wrong notification")
		}
		calls <- r.FormValue("chat_id")
		fmt.Fprint(w, `{"ok":true,"result":{"message_id":1,"chat":{"id":101,"type":"private"},"date":1}}`)
	}))
	defer server.Close()
	bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
	if err != nil {
		t.Fatal(err)
	}
	bot.Username = "TestBot"
	old := _app
	_app = &Core{App: app.App{DB: db, Bot: bot, Log: log, Config: &config.Config{}}, Ctx: ctx}
	defer func() { _app = old }()
	t.Setenv("FILE_CHANNELS", "-1001234567890")
	dispatcher := SetupDispatcher(log)
	q := mongo.RequestTitle{Title: "the chaser", Year: "2008"}
	for _, id := range []int64{101, 101, 102, 0} {
		watchImport(ctx, id, q)
	}
	watchImport(ctx, 103, mongo.RequestTitle{Title: q.Title, Year: "2020"})
	manual := mongo.AvailabilityAlert{UserID: 102, Title: q.Title, Year: q.Year}
	if _, e := saveAvailability(ctx, manual); e != nil {
		t.Fatal(e)
	}
	watchImport(ctx, 102, q)
	if rows, e := db.AvailabilityAlerts(ctx, 102, 25); e != nil || len(rows) != 1 || !rows[0].AutoUntil.IsZero() {
		t.Fatal("manual subscription lost", e)
	}
	post := &gotgbot.Message{Chat: gotgbot.Chat{Id: -1001234567890, Type: "channel", Username: proSearchStore}, MessageId: 123, Date: time.Now().Unix(), Document: &gotgbot.Document{FileUniqueId: "actual", FileId: "telegram", FileName: "The.Chaser.2008.Korean.720p.mkv", FileSize: 5000000}}
	other := *post
	other.Chat.Id = -1009876543210
	if e := dispatcher.ProcessUpdate(bot, &gotgbot.Update{ChannelPost: &other}, nil); e != nil {
		t.Fatal(e)
	}
	if _, e := db.GetFile("actual"); e == nil {
		t.Fatal("unconfigured channel indexed")
	}
	for i := 0; i < 2; i++ {
		if e := dispatcher.ProcessUpdate(bot, &gotgbot.Update{ChannelPost: post}, nil); e != nil {
			t.Fatal(e)
		}
	}
	if _, err = db.GetFile("actual"); err != nil {
		t.Fatal("post was not indexed", err)
	}
	files, e := searchCatalogContext(ctx, mongo.CatalogFilter{Query: q.Title, Year: q.Year, MediaOnly: true}, 10)
	if e != nil || len(files) != 1 || files[0].UniqueId != "actual" {
		t.Fatalf("catalog mismatch %+v %v", files, e)
	}
	rows, e := db.AvailabilityAlerts(ctx, 0, 10)
	if e != nil || len(rows) != 2 || rows[0].ReadyFile != "actual" || rows[1].ReadyFile != "actual" {
		t.Fatalf("wrong recipients %+v %v", rows, e)
	}
	_app.Admins = []int64{101}
	for _, u := range []struct {
		id, chat int64
		kind     string
	}{{102, 102, "private"}, {101, -987, "supergroup"}, {101, 102, "private"}, {101, 101, "private"}} {
		msg := &gotgbot.Message{MessageId: 80, Chat: gotgbot.Chat{Id: u.chat, Type: u.kind}, From: &gotgbot.User{Id: u.id}, Text: "/start test_ready", Entities: []gotgbot.MessageEntity{{Type: "bot_command", Length: 6}}}
		if e := dispatcher.ProcessUpdate(bot, &gotgbot.Update{Message: msg}, nil); e != nil {
			t.Fatal(e)
		}
	}
	if len(calls) != 1 || <-calls != "101" {
		t.Fatal("expected exactly one private admin preview")
	}
	if e := db.SaveUser(102); e != nil {
		t.Fatal(e)
	}
	command := func(sender int64, text string, reply bool) {
		m := &gotgbot.Message{MessageId: 99, From: &gotgbot.User{Id: sender}, Chat: gotgbot.Chat{Id: sender, Type: "private"}, Text: text, Entities: []gotgbot.MessageEntity{{Type: "bot_command", Length: int64(len(strings.Fields(text)[0]))}}}
		if reply {
			m.ReplyToMessage = &gotgbot.Message{MessageId: 98, Chat: m.Chat, Text: "reply"}
		}
		if err := dispatcher.ProcessUpdate(bot, &gotgbot.Update{Message: m}, nil); err != nil {
			t.Fatal(err)
		}
	}
	expect := func(prefix string) {
		t.Helper()
		select {
		case got := <-calls:
			if !strings.HasPrefix(got, prefix) {
				t.Fatalf("wanted %q got %q", prefix, got)
			}
		default:
			t.Fatal("no call", prefix)
		}
	}
	command(102, "/senduser 101 single", false)
	command(102, "/testnotify", false)
	if len(calls) != 0 {
		t.Fatal("non-admin access")
	}
	command(101, "/testnotify", false)
	expect("101")
	command(101, "/senduser -123 single", false)
	expect("101 Use")
	command(101, "/senduser 999 single", false)
	expect("101 No registered")
	command(101, "/senduser 102 single", false)
	expect("102 single")
	expect("101 ✅")
	command(101, "/senduser 102", true)
	expect("102 ")
	expect("101 ✅")
	oldID := importOwner.Swap(101)
	defer importOwner.Store(oldID)
	t.Setenv("RENDER_SERVICE_ID", "srv-dc0r1767bikc73bktnf0")
	bot.Username = "AutofilterMGbot"
	ownerReleaseTest(ctx, bot, 102, time.Date(2026, 12, 31, 2, 0, 0, 0, time.UTC))
	ownerReleaseTest(ctx, bot, 101, time.Date(2026, 12, 31, 2, 0, 0, 0, time.UTC))
	ownerReleaseTest(ctx, bot, 101, time.Date(2026, 12, 31, 2, 0, 0, 0, time.UTC))
	expect("101")
	if len(calls) != 0 {
		t.Fatal("unexpected sends")
	}
	// The lower-resolution post won the initial alert claim. The DM should
	// still select the highest matching indexed version.
	high := *post
	doc := *post.Document
	doc.FileUniqueId = "better"
	doc.FileId = "telegram2"
	doc.FileName = "The.Chaser.2008.Korean.1080p.mkv"
	doc.FileSize = 1500 << 20
	high.Document = &doc
	high.MessageId++
	if e := dispatcher.ProcessUpdate(bot, &gotgbot.Update{ChannelPost: &high}, nil); e != nil {
		t.Fatal(e)
	}
	first, e := db.GetFile("actual")
	if e != nil || bestMovie(ctx, manual, first).UniqueId != "better" {
		t.Fatal("wrong indexed quality", e)
	}
	if !availabilityHours(time.Now()) {
		return
	}
	for _, a := range rows {
		for i := 0; i < 2; i++ {
			if err = deliverAvailabilityAlert(ctx, bot, a); err != nil {
				t.Fatal(err)
			}
		}
	}
	if len(calls) != 2 {
		t.Fatal("expected two DMs", len(calls))
	}
	ids := map[string]bool{<-calls: true, <-calls: true}
	if !ids["101"] || !ids["102"] {
		t.Fatal(ids)
	}
}
