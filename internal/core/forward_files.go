package core

import (
	"errors"
	"fmt"
	"net/url"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

var forwardingFiles atomic.Bool

// ForwardFiles forwards an explicit range of channel posts to a destination.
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
		return reply("Usage: /forwardfiles <destination @username or -100 ID> <first post link> [last post link]\nThe selected range includes all forwardable posts, including text.")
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

	first, err := forwardingPostLink(args[2])
	if err != nil {
		return reply("Use a valid Telegram link to the first source post.")
	}
	source, err := first.GetChat(bot)
	if err != nil || source == nil || source.Type != "channel" {
		return reply("I couldn't resolve the source channel. Make sure the bot has access to it.")
	}
	if source.Id == destination.Id {
		return reply("Choose a destination channel different from the source.")
	}

	end := first.MessageId
	if len(args) == 4 {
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
	if end < first.MessageId || end-first.MessageId >= 100 {
		return reply("Choose an ascending range of up to 100 post IDs.")
	}
	if !forwardingFiles.CompareAndSwap(false, true) {
		return reply("A channel forward is already running. Try again when it finishes.")
	}
	defer forwardingFiles.Store(false)

	ids := make([]int64, 0, end-first.MessageId+1)
	for id := first.MessageId; id <= end; id++ {
		ids = append(ids, id)
	}
	forwarded, err := bot.ForwardMessagesWithContext(_app.Ctx, destination.Id, source.Id, ids, nil)
	if wait, ok := functions.AsFloodWait(err); ok && wait.Duration <= 15 {
		timer := time.NewTimer(time.Duration(wait.Duration) * time.Second)
		defer timer.Stop()
		select {
		case <-_app.Ctx.Done():
			return _app.Ctx.Err()
		case <-timer.C:
			forwarded, err = bot.ForwardMessagesWithContext(_app.Ctx, destination.Id, source.Id, ids, nil)
		}
	}
	if err != nil {
		return reply(fmt.Sprintf("Telegram couldn't confirm the forward. Check the destination before retrying.\n%s", err))
	}
	return reply(fmt.Sprintf("Forwarded %d of %d selected post IDs to %s. Skipped %d unavailable or non-forwardable posts.", len(forwarded), len(ids), destination.Title, len(ids)-len(forwarded)))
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
