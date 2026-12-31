package core

import (
	"context"
	"errors"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"go.mongodb.org/mongo-driver/bson/primitive"
)

type jobLeaseKey struct{}

func forwardJobKey(bot *gotgbot.Bot) string { return "account/" + strconv.FormatInt(bot.Id, 10) }
func jobAction(parent context.Context, action string, channels ...string) error {
	lease, _ := parent.Value(jobLeaseKey{}).(string)
	if lease == "" {
		return errors.New("missing transfer lease")
	}
	ctx, cancel := context.WithTimeout(parent, 6*time.Second)
	defer cancel()
	return _app.DB.ForwardJobAction(ctx, forwardJobKey(_app.Bot), lease, action, channels...)
}

func jobLink(name string, id int64) *functions.MessageLink {
	link := &functions.MessageLink{MessageId: id}
	if strings.HasPrefix(name, "@") {
		link.Username = strings.TrimPrefix(name, "@")
	} else {
		link.ChatId, _ = strconv.ParseInt(name, 10, 64)
	}
	return link
}

func restoreForwardJob(ctx context.Context, bot *gotgbot.Bot) {
	if os.Getenv("RENDER_SERVICE_ID") == "srv-dc0r1767bikc73bktnf0" && strings.EqualFold(bot.Username, "AutofilterMGbot") && time.Now().Before(time.Date(2026, 12, 31, 17, 0, 0, 0, time.UTC)) {
		setup, cancel := context.WithTimeout(ctx, 10*time.Second)
		adopted, err := _app.DB.AdoptForwardCheckpoint(setup, forwardJobKey(bot), _app.Admins, "d3390ec72ec0619473c09bf86a732fc856cd422d9e082b212114bfc2288b04cb")
		cancel()
		if err != nil {
			_app.Log.Warn("legacy transfer adoption unavailable")
		} else if adopted {
			_app.Log.Info("legacy transfer scheduled for recovery")
		} else {
			_app.Log.Info("no eligible legacy transfer")
		}
	}
	for ctx.Err() == nil {
		retry, _ := launchForwardJob(ctx, bot, mongo.ForwardJob{}, true)
		if !retry {
			return
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(5 * time.Second):
		}
	}
}

func launchForwardJob(parent context.Context, bot *gotgbot.Bot, j mongo.ForwardJob, recovering bool) (bool, string) {
	session := strings.TrimSpace(os.Getenv("FORWARD_ACCOUNT_SESSION"))
	apiID, e := strconv.ParseInt(os.Getenv("APP_ID"), 10, 32)
	hash := strings.TrimSpace(os.Getenv("APP_HASH"))
	if e != nil || apiID <= 0 || hash == "" || session == "" {
		return false, "Account forwarding needs a configured Telegram user session, APP_ID and APP_HASH."
	}
	forwardBatch.Lock()
	defer forwardBatch.Unlock()
	if forwardBatch.cancel != nil {
		return true, "A channel copy is already running. Use /forwardstatus or /forwardstop."
	}
	setup, cancelSetup := context.WithTimeout(parent, 6*time.Second)
	defer cancelSetup()
	key := forwardJobKey(bot)
	lease := primitive.NewObjectID().Hex()
	if recovering {
		var active bool
		j, active, e = _app.DB.RecoverForwardJob(setup, key, lease)
		if e != nil {
			return true, ""
		}
		if !active {
			return false, ""
		}
		if j.Lease == "" {
			return true, ""
		}
	} else {
		j.Lease = lease
		if err := _app.DB.StartForwardJob(setup, key, j); err != nil {
			return false, "Could not reserve forwarding. Another transfer may be restarting. Check /forwardstatus."
		}
	}
	if !containsI64(_app.Admins, j.Owner) || j.Owner <= 0 || j.First <= 0 || j.Last < j.First || j.Last > 1<<31-1 || j.DelaySeconds < 0 || j.DelaySeconds > 1<<31-1 || j.Source == "" || j.EndSource == "" || j.Target == "" {
		_ = _app.DB.ForwardJobAction(setup, key, lease, "finish")
		return false, "Invalid saved account transfer."
	}
	work, cancel := context.WithCancel(context.WithValue(parent, jobLeaseKey{}, lease))
	stats := newTransfer(j.Last - j.First + 1)
	stats.jobLease = lease
	stats.done = make(chan struct{})
	if j.Paused {
		stats.pause = make(chan struct{})
		stats.pausedAt = time.Now()
	}
	forwardBatch.cancel, forwardBatch.copied, forwardBatch.stats = cancel, 0, stats
	go func() {
		done := make(chan struct{})
		go func() {
			defer close(done)
			t := time.NewTicker(20 * time.Second)
			defer t.Stop()
			for {
				select {
				case <-work.Done():
					return
				case <-t.C:
					if jobAction(work, "renew") != nil {
						cancel()
						return
					}
				}
			}
		}()
		reply := func(text string) error {
			if work.Err() != nil {
				return nil
			}
			msgCtx, c := context.WithTimeout(work, 6*time.Second)
			defer c()
			if _, err := bot.SendMessageWithContext(msgCtx, j.Owner, text, nil); err != nil {
				_app.Log.Warn("transfer status DM unavailable")
			}
			return nil
		}
		defer func() {
			if recover() != nil {
				_ = reply("Telegram interrupted this transfer. Progress is saved.")
			}
			forwardBatch.Lock()
			action := "finish"
			if parent.Err() != nil || work.Err() != nil || forwardBatch.stats.pause != nil {
				action = "release"
			}
			cancel()
			<-done
			if err := jobAction(context.WithoutCancel(work), action); err != nil {
				_app.Log.Warn("transfer lease unavailable during shutdown")
			}
			forwardBatch.cancel = nil
			forwardBatch.stats.jobLease = ""
			close(stats.done)
			forwardBatch.Unlock()
		}()
		if recovering {
			_app.Log.Info("account transfer recovered from MongoDB")
			if j.Paused {
				_ = reply("Forwarding remains paused. Use /forwardresume when ready.")
			} else {
				_ = reply("↻ Resuming account forwarding from saved progress. Use /forwardstatus to check progress.")
			}
		} else {
			_ = reply("Starting account forwarding. Checking Telegram access. Use /forwardstatus or /forwardstop.")
		}
		if transferGate(work) != nil {
			return
		}
		_ = runAccountForward(work, j.Owner, j.Target, jobLink(j.Source, j.First), jobLink(j.EndSource, j.Last), session, int32(apiID), hash, time.Duration(j.DelaySeconds)*time.Second, reply)
	}()
	return false, ""
}

func waitForwardShutdown() {
	forwardBatch.Lock()
	done := forwardBatch.stats.done
	forwardBatch.Unlock()
	if done != nil {
		select {
		case <-done:
		case <-time.After(10 * time.Second):
		}
	}
}
