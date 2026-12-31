package core

import (
	"context"
	"errors"
	"fmt"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"net/http"
	"net/http/httptest"
	"path"
	"strings"
	"testing"
	"time"
)

func TestWebhookIngress(t *testing.T) {
	h := newTelegramHook("fake", nil, nil)
	seen := map[int64]bool{}
	processed := 0
	h.claim = func(ctx context.Context, id int64) (bool, error) {
		if id == 2 {
			return false, errors.New("offline")
		}
		fresh := !seen[id]
		seen[id] = true
		return fresh, nil
	}
	h.dispatch = func(u *gotgbot.Update) { processed++ }
	send := func(method, secret, body string, want int) {
		t.Helper()
		r := httptest.NewRequest(method, WebhookPath, strings.NewReader(body))
		r.Header.Set("X-Telegram-Bot-Api-Secret-Token", secret)
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != want {
			t.Fatalf("got %d want %d", w.Code, want)
		}
	}
	body := `{"update_id":1}`
	send("POST", h.secret, body, 503)
	h.ready.Store(true)
	send("GET", h.secret, body, 405)
	send("POST", "fake", body, 403)
	send("POST", "", body, 403)
	send("POST", h.secret, "{}", 400)
	send("POST", h.secret, `{"update_id":2}`, 503)
	send("POST", h.secret, body, 200)
	send("POST", h.secret, body, 200)
	h.drain()
	send("POST", h.secret, body, 503)
	if processed != 1 {
		t.Fatal(processed)
	}
}
func TestWebhookRegistration(t *testing.T) {
	count := 0
	h := newTelegramHook("test", nil, nil)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch path.Base(r.URL.Path) {
		case "setWebhook":
			count++
			if r.FormValue("url") != hookURL || r.FormValue("secret_token") != h.secret || r.FormValue("drop_pending_updates") == "true" || !strings.Contains(r.FormValue("allowed_updates"), "callback_query") {
				t.Error("wrong webhook settings")
			}
			fmt.Fprint(w, `{"ok":true,"result":true}`)
		case "getWebhookInfo":
			url := hookURL
			if count == 0 {
				url = ""
			}
			fmt.Fprintf(w, `{"ok":true,"result":{"url":%q}}`, url)
		default:
			t.Error("unexpected API")
			w.WriteHeader(400)
		}
	}))
	defer server.Close()
	b, e := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
	if e != nil {
		t.Fatal(e)
	}
	for _, install := range []bool{false, false, true} {
		if !h.check(context.Background(), b, install) {
			t.Fatal("verification failed")
		}
	}
	if count != 2 {
		t.Fatal(count)
	}
}
func TestWebhookIncident(t *testing.T) {
	now := time.Date(2026, 12, 31, 18, 1, 0, 0, availabilityIST)
	s := hookIncident{}
	s.observe(now, time.Time{}, true)
	for range 2 {
		s.observe(now, time.Time{}, false)
	}
	if s.pending != "" {
		t.Fatal("transient alert")
	}
	s.observe(now, time.Time{}, false)
	if !s.down || s.pending == "" {
		t.Fatal("missing alert")
	}
	s.pending = ""
	s.observe(now, time.Time{}, false)
	if s.pending != "" {
		t.Fatal("repeat")
	}
	s.observe(now, time.Time{}, true)
	if !strings.Contains(s.pending, "back online") {
		t.Fatal("no recovery")
	}
	s = hookIncident{}
	s.observe(now, now.Add(-38*time.Minute), true)
	if !strings.Contains(s.pending, "38m") {
		t.Fatal("restart gap")
	}
	s.observe(now.Add(8*time.Hour), time.Time{}, false)
	if s.pending != "" {
		t.Fatal("quiet hours")
	}
}
