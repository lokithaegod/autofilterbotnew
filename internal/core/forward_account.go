package core

import (
	"fmt"
	"os"
	"strconv"
	"strings"
	"sync/atomic"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"github.com/amarnathcjd/gogram/telegram"
)

var accountForwardRunning atomic.Bool

// ForwardAccount forwards a limited range through Telegram as the session owner.
func ForwardAccount(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg := ctx.Message
	if msg == nil || msg.From == nil || msg.Chat.Type != "private" || !_app.AuthAdmin(ctx) {
		return nil
	}
	reply := func(text string) error { _, err := msg.Reply(bot, text, nil); return err }
	args := strings.Fields(msg.Text)
	if len(args) != 3 && len(args) != 4 {
		return reply("Use /forwardaccount <destination @username or -100 ID> <first post link> [last post link].")
	}
	first, err := forwardingPostLink(args[2])
	if err != nil {
		return reply("Use a valid Telegram source post link.")
	}
	last := first
	if len(args) == 4 {
		last, err = forwardingPostLink(args[3])
		if err != nil || last.MessageId < first.MessageId {
			return reply("Use a valid last post link at or after the first post.")
		}
	}
	const maxPosts = 100
	if last.MessageId-first.MessageId >= maxPosts {
		return reply("Choose at most 100 consecutive post IDs per account-forward request.")
	}
	if !strings.HasPrefix(args[1], "@") && !strings.HasPrefix(args[1], "-100") {
		return reply("Use a destination channel @username or -100 ID.")
	}
	session := strings.TrimSpace(os.Getenv("FORWARD_ACCOUNT_SESSION"))
	apiID, idErr := strconv.ParseInt(os.Getenv("APP_ID"), 10, 32)
	apiHash := strings.TrimSpace(os.Getenv("APP_HASH"))
	if session == "" || idErr != nil || apiID <= 0 || apiHash == "" {
		return reply("Account forwarding needs a configured Telegram user session, APP_ID and APP_HASH.")
	}
	if !accountForwardRunning.CompareAndSwap(false, true) {
		return reply("An account-forward request is already running.")
	}
	defer accountForwardRunning.Store(false)

	client, err := telegram.NewClient(telegram.ClientConfig{
		AppID: int32(apiID), AppHash: apiHash, StringSession: session,
		NoUpdates: true, NoPreconnect: true, MemorySession: true, LogLevel: telegram.LogError,
		Cache: telegram.NewCache("", &telegram.CacheConfig{Memory: true, LogLevel: telegram.LogError}),
	})
	if err != nil {
		return reply("The configured Telegram session could not be initialized.")
	}
	defer client.Disconnect()
	if err := client.Connect(); err != nil {
		return reply("The configured Telegram session could not connect.")
	}
	user, err := client.GetMe()
	if err != nil || user == nil || user.Bot || user.ID != msg.From.Id {
		return reply("This command is available to the bot admin who owns the configured Telegram user session.")
	}

	if first.ChatId != 0 || last.ChatId != 0 || strings.HasPrefix(args[1], "-100") {
		// Telegram supplies private channel access hashes through the user's dialogs.
		if _, err := client.GetDialogs(&telegram.DialogOptions{}); err != nil {
			return reply("Telegram could not read the account's channel list.")
		}
	}
	source := accountSource(client, first)
	endSource := accountSource(client, last)
	if source == nil || endSource == nil || source.ChannelID != endSource.ChannelID {
		return reply("Use links from the same channel that the account can open. For private channels, the account must already be a member.")
	}
	destination := accountChannel(client, args[1])
	if destination == nil || destination.ChannelID == source.ChannelID {
		return reply("Choose a different destination channel that the account can open and post in.")
	}
	ids := make([]int32, 0, last.MessageId-first.MessageId+1)
	for id := first.MessageId; id <= last.MessageId; id++ {
		ids = append(ids, int32(id))
	}
	posts, err := client.Forward(destination, source, ids, &telegram.ForwardOptions{Silent: true})
	if err != nil {
		switch {
		case strings.Contains(err.Error(), "CHAT_FORWARDS_RESTRICTED"):
			return reply("Telegram has disabled forwarding for these posts.")
		case strings.Contains(err.Error(), "CHAT_WRITE_FORBIDDEN"), strings.Contains(err.Error(), "CHAT_ADMIN_REQUIRED"):
			return reply("The Telegram account needs permission to post in the destination channel.")
		default:
			return reply("Telegram did not confirm the forward. Check the destination before retrying.")
		}
	}
	return reply(fmt.Sprintf("Telegram confirmed %d forwarded posts out of %d requested IDs.", len(posts), len(ids)))
}

func accountSource(client *telegram.Client, link *functions.MessageLink) *telegram.InputPeerChannel {
	if link.ChatId != 0 {
		return accountChannel(client, strconv.FormatInt(link.ChatId, 10))
	}
	return accountChannel(client, "@"+link.Username)
}

func accountChannel(client *telegram.Client, name string) *telegram.InputPeerChannel {
	peer, err := client.ResolvePeer(name)
	if err != nil {
		return nil
	}
	channel, _ := peer.(*telegram.InputPeerChannel)
	return channel
}
