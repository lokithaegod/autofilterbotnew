package core

import (
	"context"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"github.com/amarnathcjd/gogram/telegram"
)

// ForwardAccount forwards a limited range through Telegram as the session owner.
func ForwardAccount(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg := ctx.Message
	if msg == nil || msg.From == nil || msg.Chat.Type != "private" || !_app.AuthAdmin(ctx) {
		return nil
	}
	reply := func(text string) error { _, err := msg.Reply(bot, text, nil); return err }
	args := strings.Fields(msg.Text)
	delay := defaultAccountForwardDelay
	if value, ok := strings.CutPrefix(args[len(args)-1], "delay="); ok {
		var err error
		delay, err = accountForwardDelay(value)
		if err != nil {
			return reply(err.Error())
		}
		args = args[:len(args)-1]
	}
	if len(args) != 3 && len(args) != 4 {
		return reply("Use /forwardaccount <destination> <first post link> [last post link], or /forwardaccount <destination> all <last post link>. Append delay=10 to set the delay in seconds.")
	}
	wholeChannel := len(args) == 4 && args[2] == "all"
	firstLink := args[2]
	if wholeChannel {
		firstLink = args[3]
	}
	first, err := forwardingPostLink(firstLink)
	if err != nil {
		return reply("Use a valid Telegram source post link.")
	}
	last := first
	if len(args) == 4 && !wholeChannel {
		last, err = forwardingPostLink(args[3])
		if err != nil || last.MessageId < first.MessageId {
			return reply("Use a valid last post link at or after the first post.")
		}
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
	forwardBatch.Lock()
	if forwardBatch.cancel != nil {
		forwardBatch.Unlock()
		return reply("A channel copy is already running. Use /forwardstatus or /forwardstop.")
	}
	work, cancel := context.WithCancel(_app.Ctx)
	forwardBatch.cancel, forwardBatch.copied = cancel, 0
	startID := first.MessageId
	if wholeChannel {
		startID = 1
	}
	forwardBatch.stats = newTransfer(last.MessageId - startID + 1)
	forwardBatch.Unlock()
	finish := func() {
		cancel()
		forwardBatch.Lock()
		forwardBatch.cancel = nil
		forwardBatch.Unlock()
	}
	if err := reply("Starting account forwarding. Checking Telegram access. Use /forwardstatus for progress or /forwardstop to stop."); err != nil {
		finish()
		return err
	}
	go func() {
		defer finish()
		defer func() {
			if recover() != nil {
				_ = reply("Telegram interrupted the transfer. Run the same command to resume from the saved checkpoint.")
			}
		}()
		_ = runAccountForward(work, msg.From.Id, args[1], first, last, wholeChannel, session, int32(apiID), apiHash, delay, reply)
	}()
	return nil
}

func runAccountForward(work context.Context, owner int64, target string, first, last *functions.MessageLink, wholeChannel bool, session string, apiID int32, apiHash string, delay time.Duration, reply func(string) error) error {

	work = context.WithValue(work, accountForwardWaitContextKey{}, accountForwardWaitState{owner: owner})
	waitCtx, cancel := context.WithTimeout(work, accountRequestTimeout)
	until, err := _app.DB.AccountForwardWait(waitCtx, owner)
	cancel()
	if err != nil {
		return reply("Could not load the saved Telegram wait from MongoDB.")
	}
	if err := waitForAccountForward(work, until, "Telegram FloodWait"); err != nil {
		return reply("Stopped during the Telegram wait. Run the same command to resume.")
	}
	client, err := telegram.NewClient(telegram.ClientConfig{
		AppID: apiID, AppHash: apiHash, StringSession: session,
		NoUpdates: true, NoPreconnect: true, MemorySession: true, LogLevel: telegram.LogError,
		Cache: telegram.NewCache("", &telegram.CacheConfig{Memory: true, LogLevel: telegram.LogError}),
	})
	if err != nil {
		return reply("The configured Telegram session could not be initialized.")
	}
	defer client.Stop()
	if err := client.Connect(); err != nil {
		return reply("The configured Telegram session could not connect.")
	}
	user, err := client.GetMe()
	if err != nil || user == nil || user.Bot || user.ID != owner {
		return reply("This command is available to the bot admin who owns the configured Telegram user session.")
	}

	source := accountSource(client, first)
	endSource := accountSource(client, last)
	destination := accountChannel(client, target)
	if source == nil || endSource == nil || destination == nil {
		if err := accountDialogs(work, client, func() bool {
			if source == nil {
				source = accountSource(client, first)
			}
			if endSource == nil {
				if first.ChatId == last.ChatId && strings.EqualFold(first.Username, last.Username) {
					endSource = source
				} else {
					endSource = accountSource(client, last)
				}
			}
			if destination == nil {
				destination = accountChannel(client, target)
			}
			return source != nil && endSource != nil && destination != nil
		}); err != nil {
			return reply("Telegram channel lookup stopped: " + err.Error())
		}
	}
	if source == nil || endSource == nil {
		return reply("The Telegram account could not find the source channel. Open it in Telegram and check that this account is a member.")
	}
	if source.ChannelID != endSource.ChannelID {
		return reply("The first and last links must point to the same Telegram channel.")
	}
	if destination == nil || destination.ChannelID == source.ChannelID {
		return reply("Choose a different destination channel that the account can open and post in.")
	}
	start := int32(first.MessageId)
	if wholeChannel {
		start = 1
	}
	if err := reply(fmt.Sprintf("Checking saved progress and duplicates for source posts %d through %d.", start, last.MessageId)); err != nil {
		return err
	}
	return accountCopyHistory(work, client, source, destination, start, int32(last.MessageId), owner, delay, reply)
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
