package core

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"io"
	"net/http"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const WebhookPath = "/telegram/update"
const hookURL = "https://autofilterbotnew-ioi4.onrender.com" + WebhookPath

var hookTarget atomic.Pointer[telegramHook]

type telegramHook struct {
	secret   string
	lastOK   atomic.Int64
	ready    atomic.Bool
	slots    chan struct{}
	mu       sync.Mutex
	closing  bool
	wg       sync.WaitGroup
	claim    func(context.Context, int64) (bool, error)
	dispatch func(*gotgbot.Update)
}

func newTelegramHook(token string, b *gotgbot.Bot, d *ext.Dispatcher) *telegramHook {
	var first sync.Once
	mac := hmac.New(sha256.New, []byte(token))
	mac.Write([]byte("cinebuddy/telegram-webhook/v1"))
	return &telegramHook{secret: hex.EncodeToString(mac.Sum(nil)), slots: make(chan struct{}, 32),
		claim: func(ctx context.Context, id int64) (bool, error) { return _app.DB.ClaimWebhook(ctx, b.Id, id) },
		dispatch: func(u *gotgbot.Update) {
			first.Do(func() { _app.Log.Info("authenticated Telegram webhook update received") })
			if d.ProcessUpdate(b, u, nil) != nil {
				_app.Log.Warn("webhook dispatch failed")
			}
		},
	}
}

func TelegramHTTP(w http.ResponseWriter, r *http.Request) {
	h := hookTarget.Load()
	if h == nil {
		w.WriteHeader(503)
		return
	}
	h.ServeHTTP(w, r)
}
func (h *telegramHook) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		w.WriteHeader(405)
		return
	}
	if h.secret == "" || !hmac.Equal([]byte(r.Header.Get("X-Telegram-Bot-Api-Secret-Token")), []byte(h.secret)) {
		w.WriteHeader(403)
		return
	}
	if !h.ready.Load() {
		w.WriteHeader(503)
		return
	}
	raw, e := io.ReadAll(http.MaxBytesReader(w, r.Body, 2<<20))
	var u gotgbot.Update
	if e != nil || json.Unmarshal(raw, &u) != nil || u.UpdateId <= 0 {
		w.WriteHeader(400)
		return
	}
	h.mu.Lock()
	if h.closing {
		h.mu.Unlock()
		w.WriteHeader(503)
		return
	}
	select {
	case h.slots <- struct{}{}:
		h.wg.Add(1)
		h.mu.Unlock()
	default:
		h.mu.Unlock()
		w.WriteHeader(503)
		return
	}
	defer func() { <-h.slots; h.wg.Done() }()
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	fresh, err := h.claim(ctx, u.UpdateId)
	if err != nil {
		w.WriteHeader(503)
		return
	}
	if fresh {
		h.dispatch(&u)
	}
	w.WriteHeader(200)
}

func (h *telegramHook) drain() {
	h.mu.Lock()
	h.closing = true
	h.mu.Unlock()
	done := make(chan struct{})
	go func() { h.wg.Wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(9 * time.Second):
	}
}

func (h *telegramHook) healthy(now time.Time) bool {
	return h.ready.Load() && now.Unix()-h.lastOK.Load() < 90
}

func (h *telegramHook) check(ctx context.Context, b *gotgbot.Bot, install bool) bool {
	if !install {
		info, e := b.GetWebhookInfoWithContext(ctx, nil)
		if e != nil || info == nil {
			return false
		}
		if info.Url == hookURL && !(info.PendingUpdateCount > 0 && time.Now().Unix()-info.LastErrorDate < 90 && strings.Contains(info.LastErrorMessage, "403")) {
			return info.PendingUpdateCount == 0 || time.Now().Unix()-info.LastErrorDate > 90
		}
	}
	ok, err := b.SetWebhookWithContext(ctx, hookURL, &gotgbot.SetWebhookOpts{SecretToken: h.secret, MaxConnections: 8, AllowedUpdates: botPollingOptions().GetUpdatesOpts.AllowedUpdates})
	if err != nil || !ok {
		return false
	}
	info, e := b.GetWebhookInfoWithContext(ctx, nil)
	return e == nil && info != nil && info.Url == hookURL && (info.PendingUpdateCount == 0 || time.Now().Unix()-info.LastErrorDate > 90)
}

type hookIncident struct {
	failures int
	down     bool
	pending  string
}

func (s *hookIncident) observe(now, prev time.Time, good bool) {
	if !availabilityHours(now) {
		*s = hookIncident{}
		return
	}
	if !good {
		s.failures++
		if s.failures >= 3 && !s.down {
			s.down = true
			s.pending = "🔴 CB MOVIE FINDER failed three health checks. Telegram delivery or MongoDB may be unavailable. Automatic checks continue."
		}
		return
	}
	s.failures = 0
	gap := now.Sub(prev)
	if s.down || (!prev.IsZero() && gap >= 2*time.Minute && availabilityHours(prev) && requestDay(now.Add(-time.Hour)).Equal(requestDay(prev.Add(-time.Hour)))) {
		s.pending = "🟢 CB MOVIE FINDER is back online. Telegram webhook and MongoDB checks passed."
		if !prev.IsZero() && gap >= time.Minute {
			s.pending += fmt.Sprintf("\nTime since last healthy check — %s", gap.Round(time.Second))
		}
	}
	s.down = false
}

func (c *Core) monitorHook(ctx context.Context) {
	h := c.hook
	var incident hookIncident
	tick := time.NewTicker(30 * time.Second)
	defer tick.Stop()
	installed := false
	for ctx.Err() == nil {
		probe, stop := context.WithTimeout(ctx, 12*time.Second)
		if !h.ready.Load() && c.DB.InitWebhook(probe) == nil {
			h.ready.Store(true)
		}
		good := h.ready.Load() && h.check(probe, c.Bot, !installed)
		now := time.Now()
		var prev time.Time
		if good {
			if !installed {
				c.Log.Info("Telegram webhook registered and verified")
				installed = true
			}

			var err error
			prev, err = c.DB.WebhookHeartbeat(probe, c.Bot.Id, now)
			good = err == nil
			if good {
				h.lastOK.Store(now.Unix())
			}
		}
		stop()
		if !good {
			c.Log.Warn("webhook or database probe failed")
		}
		incident.observe(now, prev, good)
		if id := importOwner.Load(); incident.pending != "" && id > 0 && containsI64(c.Admins, id) {
			send, cancel := context.WithTimeout(ctx, 8*time.Second)
			_, err := c.Bot.SendMessageWithContext(send, id, incident.pending, nil)
			cancel()
			if err == nil {
				incident.pending = ""
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
	}
}
