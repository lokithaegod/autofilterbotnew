package core

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path"
	"strings"
	"testing"
	"time"

	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.uber.org/zap"
)

func TestRequestFilters(t *testing.T) {
	lookup := func(s string) (string, error) {
		if s == "interstelar" {
			return "interstellar", nil
		}
		return "", nil
	}
	for _, raw := range []string{"hi", "HELLO", "/start", "t.me/group", "https://example.com", "zzzzzz", "asdfghjkl", "9999999999", "@user", "help"} {
		if _, ok := requestQuery(raw, parseMovieSearch(raw), lookup); ok {
			t.Errorf("spam accepted %q", raw)
		}
	}
	q, ok := requestQuery("Interstelar 2014 Tamil", parseMovieSearch("Interstelar 2014 Tamil"), lookup)
	if !ok || q.Title != "interstellar" || q.Year != "2014" || q.Audio != "tam" {
		t.Fatal(q)
	}
	for n, w := range map[int]int{49: 0, 50: 50, 101: 100, 250: 250, 510: 500} {
		if demandLevel(n) != w {
			t.Fatal(n)
		}
	}
}

func TestRequestView(t *testing.T) {
	now := time.Date(2026, 12, 20, 18, 31, 0, 0, time.UTC)
	for period, w := range map[string]string{"1": "21", "y": "20", "7": "15", "30": "22"} {
		start, _, _ := (requestView{period: period}).window(now)
		if start.Format("02") != w {
			t.Fatal(start)
		}
	}
	r := mongo.RequestReport{}
	for i := 1; i <= 8; i++ {
		r.Rows = append(r.Rows, mongo.RequestRow{Item: mongo.RequestTitle{ID: fmt.Sprintf("%024x", i), Title: "sample", Status: mongo.Pending}, Users: i})
	}
	text, keys := (requestView{period: "1", filter: "pending"}).list(r, now)
	if !strings.Contains(text, "Page 1/2") || !strings.HasSuffix(keys[0][0].Text, "· 8") {
		t.Fatal(text)
	}
	for _, row := range keys {
		for _, b := range row {
			if _, ok := parseRequestView(b.CallbackData); !ok || len(b.CallbackData) > 64 {
				t.Fatal(b)
			}
		}
	}
	for _, data := range []string{"rq|view|7|all|0|", "rq|done|7|all|-2|123", "rq|delete|7|all|0|", "rq|csv|0|all|0|"} {
		if _, ok := parseRequestView(data); ok {
			t.Fatal(data)
		}
	}
	r.Rows[0].Item.Title = "=BAD"
	csv, e := requestCSV(r.Rows)
	if e != nil || !strings.Contains(string(csv), "'=BAD") || strings.Contains(string(csv), r.Rows[0].Item.ID) {
		t.Fatal("unsafe export")
	}
}

func TestRequestFlow(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("requires isolated local mongod on 27189")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	log := zap.NewNop()
	db, err := mongo.NewClient(ctx, "mongodb://127.0.0.1:27189", log, mongo.NewClientOpts{DatabaseName: "test_flow_" + primitive.NewObjectID().Hex()})
	if err != nil {
		t.Fatal(err)
	}
	defer db.Shutdown()
	calls := make(chan string, 30)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		method := path.Base(r.URL.Path)
		if method == "answerCallbackQuery" {
			fmt.Fprint(w, `{"ok":true,"result":true}`)
			return
		}
		if r.FormValue("chat_id") != "200" {
			t.Errorf("unexpected destination %s", r.FormValue("chat_id"))
		}
		calls <- method + " " + r.FormValue("text")
		fmt.Fprint(w, `{"ok":true,"result":{"message_id":1,"chat":{"id":200,"type":"private"},"date":1}}`)
	}))
	defer server.Close()
	bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
	if err != nil {
		t.Fatal(err)
	}
	previous := _app
	_app = &Core{App: app.App{DB: db, Bot: bot, Log: log, Admins: []int64{200}, Config: &config.Config{}}, Ctx: ctx}
	defer func() { _app = previous }()
	call := func(user int64, kind, data string) {
		msg := gotgbot.Message{MessageId: 1, From: &gotgbot.User{Id: user}, Chat: gotgbot.Chat{Id: user, Type: kind}, Text: "/requests"}
		u := &gotgbot.Update{Message: &msg}
		if data != "" {
			u = &gotgbot.Update{CallbackQuery: &gotgbot.CallbackQuery{Id: "cb", From: *msg.From, Message: msg, Data: data}}
		}
		if e := RequestDashboard(bot, ext.NewContext(bot, u, nil)); e != nil {
			t.Fatal(e)
		}
	}
	expect := func(s string) {
		select {
		case got := <-calls:
			if !strings.Contains(got, s) {
				t.Fatalf("want %q got %q", s, got)
			}
		default:
			t.Fatalf("missing %q", s)
		}
	}
	call(100, "private", "")
	call(200, "supergroup", "")
	call(100, "private", "rq|csv|1|all|0|")
	if len(calls) > 0 {
		t.Fatal("non-admin or group got access")
	}
	today := requestDay(time.Now())
	search := ext.NewContext(bot, &gotgbot.Update{Message: &gotgbot.Message{MessageId: 2, From: &gotgbot.User{Id: 200}, Chat: gotgbot.Chat{Id: 200, Type: "private"}, Text: "Synthetic Title"}}, nil)
	if _, err := _autofilter(bot, search); err != nil {
		t.Fatal(err)
	}
	expect("synthetic title")
	for i := 1; i <= 49; i++ {
		trackMissingRequest(&gotgbot.Message{From: &gotgbot.User{Id: int64(i)}, Text: "Synthetic Title"}, movieSearch{title: "synthetic title"})
	}
	report, err := db.RequestStats(ctx, today, today.AddDate(0, 0, 1), "")
	if err != nil || report.Users != 50 {
		t.Fatalf("report %v err %v", report, err)
	}
	q := report.Rows[0].Item
	for i := 0; i < 2; i++ {
		if e := sendRequestDemand(ctx, bot, today); e != nil {
			t.Fatal(e)
		}
	}
	expect("50+ requesters")
	if len(calls) > 0 {
		t.Fatal("duplicate notification")
	}
	call(200, "private", "")
	expect("50 unique users")
	call(200, "private", "rq|view|1|pending|0|"+q.ID)
	expect("High demand")
	call(200, "private", "rq|csv|1|pending|0|")
	expect("sendDocument")
	call(200, "private", "rq|check|1|pending|0|"+q.ID)
	expect("No matching file")
	if e := db.SaveFile(&model.File{UniqueId: "fixture", FileId: "fixture", FileName: "synthetic title 2026", FileType: "video"}); e != nil {
		t.Fatal(e)
	}
	if found, e := checkRequest(ctx, q); !found || e != nil {
		t.Fatalf("expected matched file %v %v", found, e)
	}
	call(200, "private", "rq|stats|1|fulfilled|0|"+q.ID)
	expect("FULFILLED")
	call(200, "private", "rq|open|1|fulfilled|0|"+q.ID)
	expect("PENDING")
	call(200, "private", "rq|ignore|1|pending|0|"+q.ID)
	expect("IGNORED")
	call(200, "private", "rq|open|1|ignored|0|"+q.ID)
	expect("PENDING")
	call(200, "private", "rq|done|1|pending|0|"+q.ID)
	expect("FULFILLED")
	if e := db.SaveFile(&model.File{UniqueId: "premium", FileId: "premium", FileName: "premium fixture 2026", FileType: "video", ChatId: model.PremiumChannelID}); e != nil {
		t.Fatal(e)
	}
	if ok, e := requestAvailable(ctx, mongo.RequestTitle{Title: "premium fixture", Year: "2026"}); !ok || e != nil {
		t.Fatalf("missing premium match: %v", e)
	}
	if ok, e := requestAvailable(ctx, mongo.RequestTitle{Title: "premium fixture", Year: "1995"}); ok || e != nil {
		t.Fatalf("wrong release match: %v", e)
	}
	if err := db.SaveTitleAlias(ctx, "aot", "aakasam lo oka tara"); err != nil {
		t.Fatal(err)
	}
	alias := "aakasamlo oka tara"
	if err := db.RecordMiss(ctx, mongo.RequestTitle{Title: alias}, 200, today, time.Now()); err != nil {
		t.Fatal(err)
	}
	report, err = db.RequestStats(ctx, today, today.AddDate(0, 0, 1), "")
	if err != nil {
		t.Fatal(err)
	}
	v := requestView{period: "1", filter: "pending", action: "alias"}
	for _, row := range report.Rows {
		if row.Item.Title == alias {
			v.id = row.Item.ID
		}
	}
	text, keys, err := v.aliasPanel(ctx, 200)
	if err != nil || !strings.Contains(text, "aot → aakasam lo oka tara") {
		t.Fatal(text, err)
	}
	var pick string
	for _, row := range keys {
		for _, btn := range row {
			if btn.Text == "→ aakasam lo oka tara" {
				pick = btn.CallbackData
			}
		}
	}
	if pick == "" {
		t.Fatal("missing joined-title suggestion")
	}
	call(200, "private", pick)
	expect("New · aakasamlo oka tara → aakasam lo oka tara")
	if name, e := db.FindTitleAlias(ctx, alias); name != "" || e != nil {
		t.Fatal("saved without approval", e)
	}

	d := requestDraft{view: v, user: 200, alias: alias, target: "synthetic title"}
	text, keys, err = d.preview(ctx)
	if err != nil || !strings.Contains(text, "filters · 1") {
		t.Fatal(text, err)
	}
	call(200, "private", keys[1][1].CallbackData)
	expect("Cancelled")
	call(200, "private", keys[0][0].CallbackData)
	expect(expiredDraft)
	call(200, "private", v.btn("Edit", "edit", d.save("edit")).CallbackData)
	prompt := <-calls
	if !strings.Contains(prompt, editIntro) {
		t.Fatal(prompt)
	}
	reply := &gotgbot.Message{From: &gotgbot.User{Id: 200}, Chat: gotgbot.Chat{Id: 200, Type: "private"}, Text: "synthetic title", ReplyToMessage: &gotgbot.Message{From: &gotgbot.User{Id: bot.Id}, Text: prompt[strings.Index(prompt, editIntro):]}}
	if e := PrivateLastFile(bot, ext.NewContext(bot, &gotgbot.Update{Message: reply}, nil)); e != nil {
		t.Fatal(e)
	}
	expect("New · " + alias + " → synthetic title")
	if name, e := db.FindTitleAlias(ctx, alias); name != "" || e != nil {
		t.Fatal("edit wrote alias", e)
	}
	_, keys, err = d.preview(ctx)
	if err != nil {
		t.Fatal(err)
	}
	call(200, "private", keys[0][0].CallbackData)
	expect("✅ Saved")
	if name, e := db.FindTitleAlias(ctx, alias); name != d.target || e != nil {
		t.Fatal(name, e)
	}
	d.target = "premium fixture"
	text, keys, err = d.preview(ctx)
	if err != nil || !strings.Contains(text, "Replace · "+alias+" → synthetic title") {
		t.Fatal(text, err)
	}
	if err := db.SaveTitleAlias(ctx, alias, "another decision"); err != nil {
		t.Fatal(err)
	}
	call(200, "private", keys[0][0].CallbackData)
	expect("Alias has changed")
	if name, e := db.FindTitleAlias(ctx, alias); name != "another decision" || e != nil {
		t.Fatal(name, e)
	}
}

func TestRequestAliasReview(t *testing.T) {
	for _, bad := range []string{"alias", "aot|aot", "aot|title|extra", "show s01e01|other", "aot|"} {
		if _, _, ok := parseAliasPair(bad); ok {
			t.Fatal(bad)
		}
	}
	d := requestDraft{user: 42, view: requestView{period: "30", filter: "fulfilled", page: 999999}}
	key := d.save("pick")
	if _, ok := takeDraft(key, 42, "approve"); ok {
		t.Fatal("skipped preview")
	}
	if _, ok := takeDraft(key, 41, "pick"); ok {
		t.Fatal("other admin")
	}
	if _, ok := takeDraft(key, 42, "pick"); !ok {
		t.Fatal("owner blocked")
	}
	if _, ok := takeDraft(key, 42, "pick"); ok {
		t.Fatal("replay")
	}
	for _, op := range []string{"alias", "pick", "approve", "cancel", "edit"} {
		data := d.view.btn("", op, key).CallbackData
		if _, ok := parseRequestView(data); !ok || len(data) > 64 {
			t.Fatal(data)
		}
	}
	if got := requestGoogle(mongo.RequestTitle{Title: "one & two", Year: "2026", Audio: "tamil"}).Url; got != "https://www.google.com/search?q=one+%26+two+2026+movie+series+alternate+titles" {
		t.Fatal(got)
	}
}
