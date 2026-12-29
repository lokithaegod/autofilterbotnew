package index

import (
	"context"
	"fmt"
	"os"
	"strconv"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/amarnathcjd/gogram/telegram"
	"github.com/pkg/errors"
	"go.uber.org/zap"
)

// Default API Credentials from tgx, generating your own and setting as env vars is recommended
const (
	DefaultAppID   = 21724
	DefaultAppHash = "3e0cb5efcd52300aec5994fdfc5bdc16"
)

// Operation handles and manages the index operation.
type Operation struct {
	*model.Index

	db  database.Database
	log *zap.Logger
	bot *gotgbot.Bot

	// for accurate calculation of ETA

	startTime        time.Time // time at which this intance of operation was started/resumed
	startMessageID   int64     // msg id at which this intance of operation started/resumed
	mtprotoChannelID int64

	cancelFunc context.CancelFunc
}

// NewOperation creates a new index operation and context to pass to *Operation.Run.
func (m *Manager) NewOperation(ctx context.Context, i *model.Index, db database.Database, log *zap.Logger, b *gotgbot.Bot) (context.Context, *Operation) {
	ctx2, cancel := context.WithCancel(ctx)
	return ctx2, &Operation{
		Index:      i,
		db:         db,
		log:        log,
		bot:        b,
		cancelFunc: cancel,
	}
}

const (
	defaultBatchSize = 200

	progressUpdateSeconds = 10 // number of seconds after which progress msg should be updated
)

// Run starts the index operation from the given CurrentMessageID until EndMessageID.
func (o *Operation) run(ctx context.Context) {
	// updates the progress msg to a basic start msg, also doubles as a check if the msg exists and can be edited
	startText := fmt.Sprintf("index from %d at %d to %d ...", o.StartMessageID, o.CurrentMessageID, o.EndMessageID)

	if len(o.RetryPosts) > 0 {
		startText = fmt.Sprintf("Retrying %d failed posts from index run %s…", len(o.RetryPosts), o.RetrySource)
	} else if o.CurrentMessageID <= o.StartMessageID {
		startText = "Starting " + startText
	} else {
		startText = "Resuming " + startText
	}

	progressM, err := o.bot.SendMessage(o.ProgressMessageChatID, startText, &gotgbot.SendMessageOpts{})
	if err != nil {
		o.log.Error(err.Error(), zap.String("pid", o.ID), zap.Int64("chat_id", o.ProgressMessageChatID))
		o.bot.SendMessage(o.ProgressMessageChatID, fmt.Sprintf("🛑 Index Stopped: Unable to Update Progress Message: <code>%s</code>", err.Error()), &gotgbot.SendMessageOpts{
			ParseMode:   gotgbot.ParseModeHTML,
			ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{o.ResumeButton()}}},
		})

		return
	}

	//TODO: refactor error msg code

	var (
		appID   = DefaultAppID
		appHash = DefaultAppHash
	)

	if s := os.Getenv("APP_ID"); s != "" {
		id, err := strconv.ParseInt(s, 10, 32)
		if err != nil {
			o.log.Debug("index: failed to parse app id from environment", zap.Error(err), zap.String("val", s))
		} else {
			if s := os.Getenv("APP_HASH"); s != "" {
				appID = int(id)
				appHash = s
			} else {
				o.log.Warn("index: app id is set but app hash is empty, operation starting using deafult credentials")
			}
		}
	}

	c, err := telegram.NewClient(telegram.ClientConfig{
		// Telegram assigned this bot to DC 5 (USER_MIGRATE_X).
		DataCenter:    5,
		AppID:         int32(appID),
		AppHash:       appHash,
		NoUpdates:     true,
		MemorySession: true,
		LogLevel:      telegram.LogError,
		DisableCache:  true,
	})
	if err != nil {
		o.log.Error(fmt.Sprintf("index: create client failed: %v", err), zap.String("pid", o.ID))
		o.bot.SendMessage(o.ProgressMessageChatID, fmt.Sprintf("🛑 Index Stopped: Unable to Create Client: <code>%s</code>", err.Error()), &gotgbot.SendMessageOpts{
			ParseMode:   gotgbot.ParseModeHTML,
			ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{o.ResumeButton()}}},
		})

		return
	}

	defer c.Stop()
	err = indexLogin.login(ctx, time.Now, func() error { return safeLogin(func() error { return c.LoginBot(o.bot.Token) }) })
	if err != nil {
		var cooldown loginCooldown
		if errors.As(err, &cooldown) {
			o.pauseAfterFailure(cooldown.Error())
			return
		}
		o.log.Error(fmt.Sprintf("index: login bot failed: %v", err), zap.String("pid", o.ID))
		o.bot.SendMessage(o.ProgressMessageChatID, fmt.Sprintf("🛑 Index Stopped: Unable to Login Bot: <code>%s</code>", err.Error()), &gotgbot.SendMessageOpts{
			ParseMode:   gotgbot.ParseModeHTML,
			ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{o.ResumeButton()}}},
		})

		return
	}

	_, err = c.GetMe()
	if err != nil {
		o.log.Error(fmt.Sprintf("index: getme failed: %v", err), zap.String("pid", o.ID))
		o.bot.SendMessage(o.ProgressMessageChatID, fmt.Sprintf("🛑 Index Stopped: Unable to Invoke Method: <code>%s</code>", err.Error()), &gotgbot.SendMessageOpts{
			ParseMode:   gotgbot.ParseModeHTML,
			ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{o.ResumeButton()}}},
		})

		return
	}

	inputChannel, err := getChat(c, o.ChannelID)
	if err != nil {
		// A public username lets MTProto resolve the channel's access hash.
		// Confirm the resolved peer is the exact source saved in this job.
		if chat, chatErr := o.bot.GetChat(o.ChannelID, nil); chatErr == nil && chat.Username != "" {
			peer, resolveErr := c.ResolvePeer(chat.Username)
			if channel, ok := peer.(*telegram.InputPeerChannel); resolveErr == nil &&
				ok && channel.ChannelID == TDLibChannelIDToPlain(o.ChannelID) {
				inputChannel = &telegram.InputChannelObj{ChannelID: channel.ChannelID, AccessHash: channel.AccessHash}
				err = nil
			}
		}
	}
	if err != nil {
		o.log.Error("index: channel lookup failed", zap.Error(err), zap.String("pid", o.ID), zap.Int64("tdlib_id", o.ChannelID))
		o.pauseAfterFailure(fmt.Sprintf("🛑 Index paused. Telegram could not resolve source channel %d. Progress is saved. Check that the bot can access the original channel before tapping Resume. If the source changed, start a new job from a post in the correct channel.", o.ChannelID))
		return
	}

	updateTicker := time.NewTicker(time.Second * time.Duration(progressUpdateSeconds))
	defer updateTicker.Stop()
	o.startTime = time.Now()
	o.startMessageID = o.CurrentMessageID
	o.mtprotoChannelID = inputChannel.ChannelID

	for {
		select {
		case <-ctx.Done():
			// operation paused either by the user or application quitting, not operation completion
			o.pushToDB()

			progressBuilder := o.buildProgressMessage()

			progressBuilder.WriteString("\n<b>Index Operation Paused ▶️</b>")

			_, _, err := progressM.EditText(o.bot, progressBuilder.String(), &gotgbot.EditMessageTextOpts{
				ParseMode: gotgbot.ParseModeHTML,
				ReplyMarkup: gotgbot.InlineKeyboardMarkup{
					InlineKeyboard: [][]gotgbot.InlineKeyboardButton{
						{o.ResumeButton(), o.ModifyButton(), o.CancelButton()},
					},
				},
			})
			if err != nil {
				o.log.Warn(fmt.Sprintf("index: failed to update paused message: %v", err), zap.String("pid", o.ID), zap.Int64("message_id", progressM.MessageId))
			}

			return
		default:
			messageChunk := o.inputMessageSlice()
			if len(messageChunk) == 0 {
				o.finish(progressM)
				return
			}

			rawMsgs, err := c.ChannelsGetMessages(inputChannel, messageChunk)
			if err != nil {
				seconds, floodWait, parseErr := ParseMtProtoFloodwait(err)
				if floodWait && parseErr == nil && seconds > 0 {
					timer := time.NewTimer(time.Duration(seconds) * time.Second)
					select {
					case <-ctx.Done():
					case <-timer.C:
					}
					timer.Stop()
					continue
				}

				o.log.Warn("index: Telegram could not fetch batch", zap.Error(err), zap.String("pid", o.ID))
				o.pushToDB()
				first := messageChunk[0].(*telegram.InputMessageID).ID
				last := messageChunk[len(messageChunk)-1].(*telegram.InputMessageID).ID
				_, _ = o.bot.SendMessage(o.ProgressMessageChatID, fmt.Sprintf(
					"🛑 Telegram could not fetch the batch between <a href='%s'>post %d</a> and <a href='%s'>post %d</a>. Resume to retry the pending posts.",
					o.postLink(int64(first)), first, o.postLink(int64(last)), last), &gotgbot.SendMessageOpts{
					ParseMode:   gotgbot.ParseModeHTML,
					ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{o.ResumeButton()}}},
				})

				return
			}

			msgs := make([]telegram.Message, 0)

			switch m := rawMsgs.(type) {
			case *telegram.MessagesChannelMessages:
				msgs = m.Messages
			case *telegram.MessagesMessagesObj:
				msgs = m.Messages
			case *telegram.MessagesMessagesSlice:
				msgs = m.Messages
			case *telegram.MessagesMessagesNotModified:

			}

			o.processBatch(messageChunk, msgs)
			o.CurrentMessageID = int64(messageChunk[len(messageChunk)-1].(*telegram.InputMessageID).ID)
			o.pushToDB()
			select {
			case <-updateTicker.C:
				progress := o.buildProgressMessage()
				progress.WriteString("\n<b>Index in Progress ⚡️</b>")
				_, _, _ = progressM.EditText(o.bot, progress.String(), &gotgbot.EditMessageTextOpts{
					ParseMode:   gotgbot.ParseModeHTML,
					ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{o.PauseButton(), o.CancelButton()}}},
				})
			default:
			}
		}
	}
}

// pushToDB updates the progress of the operation in the database. Errors are output to logger.
func (o *Operation) pushToDB() {
	update := map[string]interface{}{
		"current":  o.CurrentMessageID,
		"saved":    o.Saved,
		"failed":   o.Failed,
		"outcomes": o.Outcomes,
	}

	_, err := o.db.UpdateIndexOperation(o.ID, update)
	if err != nil {
		o.log.Error(fmt.Sprintf("index: failed to update db values %v", err), zap.String("pid", o.ID))
	}
}

// getChat fetches a channel and it's access hash from it's botapi/tdlib id.
func getChat(client *telegram.Client, id int64) (*telegram.InputChannelObj, error) {
	rawChats, err := client.ChannelsGetChannels([]telegram.InputChannel{&telegram.InputChannelObj{ChannelID: TDLibChannelIDToPlain(id), AccessHash: 0}})
	if err != nil {
		return nil, errors.Wrap(err, "request failed")
	}

	var chats []telegram.Chat

	switch c := rawChats.(type) {
	case *telegram.MessagesChatsObj:
		chats = c.Chats
	case *telegram.MessagesChatsSlice:
		chats = c.Chats
	default:
		return nil, errors.New("unknown chats type")
	}

	if len(chats) == 0 {
		return nil, errors.New("chats list is empty")
	}

	switch c := chats[0].(type) {
	case *telegram.Channel:
		return &telegram.InputChannelObj{ChannelID: c.ID, AccessHash: c.AccessHash}, nil
	case *telegram.ChatObj:
		return &telegram.InputChannelObj{ChannelID: c.ID, AccessHash: 0}, nil // probably should just skip regular chats
	case *telegram.ChannelForbidden:
		return nil, errors.New("channel forbidden")
	case *telegram.ChatEmpty:
		return nil, errors.New("chat empty")
	case *telegram.ChatForbidden:
		return nil, errors.New("chat forbidden")
	default:
		return nil, errors.New(fmt.Sprintf("unknown chat type: %T", c))
	}
}
