package core

import (
	"context"
	"errors"
	"fmt"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

var forwardBatch struct {
	sync.Mutex
	cancel     context.CancelFunc
	copied     int64
	waitUntil  time.Time
	waitReason string
}

// ForwardFiles copies an explicit range of channel posts to a destination.
func ForwardFiles(bot *gotgbot.Bot, ctx *ext.Context) error {
	m := ctx.Message
	if m == nil || m.Chat.Type != "private" || !_app.AuthAdmin(ctx) {
		return nil
	}

	reply := func(message string) error {
		_, err := m.Reply(bot, message, nil)
		return err
	}
	args := strings.Fields(m.Text)
	if len(args) != 3 && len(args) != 4 {
		return reply("Usage: /forwardfiles <destination @username or -100 ID> <first post link> [last post link]\nTo copy the entire channel through its latest post, use: /forwardfiles <destination> all <latest post link>\nCopyable text posts are included.")
	}

	var destination *gotgbot.ChatFullInfo
	var err error
	if username, ok := strings.CutPrefix(args[1], "@"); ok && username != "" {
		destination, err = functions.GetChatFromUsername(bot, username)
	} else if id, parseErr := strconv.ParseInt(args[1], 10, 64); parseErr == nil && strings.HasPrefix(args[1], "-100") {
		destination, err = bot.GetChat(id, nil)
	}
	if err != nil || destination == nil || destination.Type != "channel" {
		return reply("I couldn't resolve the destination channel. Check its @username or -100 ID and make sure the bot has permission to post there.")
	}

	wholeChannel := len(args) == 4 && args[2] == "all"
	firstLink := args[2]
	if wholeChannel {
		firstLink = args[3]
	}
	first, err := forwardingPostLink(firstLink)
	if err != nil {
		return reply("Use a valid Telegram link to the first source post.")
	}
	source, err := first.GetChat(bot)
	if err != nil || source == nil || source.Type != "channel" {
		return reply("I couldn't resolve the source channel. Make sure the bot has access to it.")
	}
	if source.HasProtectedContent {
		return reply("Telegram forwarding is disabled for the source channel.")
	}
	if source.Id == destination.Id {
		return reply("Choose a destination channel different from the source.")
	}

	start, end := first.MessageId, first.MessageId
	if wholeChannel {
		start = 1
	} else if len(args) == 4 {
		last, err := forwardingPostLink(args[3])
		if err != nil {
			return reply("Use a valid Telegram link to the last source post.")
		}
		lastSource, err := last.GetChat(bot)
		if err != nil || lastSource == nil || lastSource.Id != source.Id {
			return reply("Both post links must point to the same source channel.")
		}
		end = last.MessageId
	}
	if end < start {
		return reply("The last post must be at or after the first post.")
	}
	forwardBatch.Lock()
	if forwardBatch.cancel != nil {
		forwardBatch.Unlock()
		return reply("A channel copy is already running. Try again when it finishes.")
	}
	work, cancel := context.WithCancel(_app.Ctx)
	forwardBatch.cancel, forwardBatch.copied = cancel, 0
	forwardBatch.Unlock()
	finish := func() {
		cancel()
		forwardBatch.Lock()
		forwardBatch.cancel = nil
		forwardBatch.Unlock()
	}
	if err := reply(fmt.Sprintf("Copying post IDs %d through %d to %s.", start, end, destination.Title)); err != nil {
		finish()
		return err
	}

	go func() {
		defer finish()
		const batchSize = 5
		opts := &gotgbot.CopyMessagesOpts{DisableNotification: true, RequestOpts: &gotgbot.RequestOpts{Timeout: 60 * time.Second}}
		var sent int64
		for next := start; next <= end; next += batchSize {
			if work.Err() != nil {
				_ = reply(fmt.Sprintf("Copy stopped after %d confirmed posts. Next source post ID: %d.", sent, next))
				return
			}
			last := min(next+batchSize-1, end)
			ids := make([]int64, 0, last-next+1)
			for id := next; id <= last; id++ {
				ids = append(ids, id)
			}

			var copied []gotgbot.MessageId
			var err error
			for {
				copied, err = bot.CopyMessagesWithContext(_app.Ctx, destination.Id, source.Id, ids, opts)
				wait, limited := functions.AsFloodWait(err)
				if !limited {
					break
				}
				timer := time.NewTimer(time.Duration(wait.Duration) * time.Second)
				select {
				case <-work.Done():
					timer.Stop()
					_ = reply(fmt.Sprintf("Copy stopped after %d confirmed posts. Next source post ID: %d.", sent, next))
					return
				case <-timer.C:
				}
			}
			if err != nil {
				if !emptyCopyBatch(err) {
					_ = reply(fmt.Sprintf("Stopped after copying %d posts. Telegram could not confirm post IDs %d–%d. Check the destination before resuming to avoid duplicates. Reason: %s", sent, next, last, copyFailureReason(err)))
					return
				}
			}
			sent += int64(len(copied))
			forwardBatch.Lock()
			forwardBatch.copied = sent
			forwardBatch.Unlock()
		}
		total := end - start + 1
		_ = reply(fmt.Sprintf("Copied %d posts to %s. Skipped %d unavailable or non-copyable post IDs.", sent, destination.Title, total-sent))
	}()
	return nil
}

// Telegram implements copyMessages through its internal forwarding API.
// It can return a forwarding error even though the bot requested a copy.
func emptyCopyBatch(err error) bool {
	var telegramErr *gotgbot.TelegramError
	if !errors.As(err, &telegramErr) || telegramErr.Code != 400 {
		return false
	}
	description := strings.TrimPrefix(strings.ToLower(telegramErr.Description), "bad request: ")
	switch description {
	case "message to copy not found", "message to forward not found", "messages can't be forwarded", "there are no messages to forward":
		return true
	default:
		return false
	}
}

func copyFailureReason(err error) string {
	var telegramErr *gotgbot.TelegramError
	if errors.As(err, &telegramErr) {
		return fmt.Sprintf("Telegram API error %d: %s", telegramErr.Code, telegramErr.Description)
	}
	if errors.Is(err, context.DeadlineExceeded) {
		return "Telegram request timed out"
	}
	return "Telegram request failed before confirmation"
}

func forwardingPostLink(raw string) (*functions.MessageLink, error) {
	if strings.HasPrefix(raw, "t.me/") {
		raw = "https://" + raw
	}
	link, err := url.Parse(raw)
	if err != nil || link.Scheme != "https" || !strings.EqualFold(link.Host, "t.me") {
		return nil, errors.New("expected a t.me post link")
	}
	parts := strings.Split(strings.TrimPrefix(link.Path, "/"), "/")
	if len(parts) != 2 && (len(parts) != 3 || parts[0] != "c") {
		return nil, errors.New("expected a channel post link")
	}
	result, err := functions.ParseMessageLink(link.Path)
	if err != nil || result.MessageId <= 0 || result.MessageId > 1<<31-1 {
		return nil, errors.New("invalid post ID")
	}
	return result, nil
}

// ForwardBatchControl reports or stops the current manual channel copy.
func ForwardBatchControl(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg := ctx.Message
	if msg == nil || msg.Chat.Type != "private" || !_app.AuthAdmin(ctx) {
		return nil
	}
	forwardBatch.Lock()
	running, copied := forwardBatch.cancel != nil, forwardBatch.copied
	until, reason := forwardBatch.waitUntil, forwardBatch.waitReason
	stop := strings.HasPrefix(strings.Fields(msg.Text)[0], "/forwardstop")
	if running && stop {
		forwardBatch.cancel()
	}
	forwardBatch.Unlock()
	status := "No channel copy is running."
	if running {
		status = fmt.Sprintf("Channel copy running. %d posts confirmed.", copied)
		if remaining := time.Until(until); remaining > 0 {
			status += fmt.Sprintf(" %s. Remaining wait: %s.", reason, (remaining + time.Second - 1).Truncate(time.Second))
		}
		if stop {
			status = "Stopping the channel copy."
		}
	}
	_, err := msg.Reply(bot, status, nil)
	return err
}
