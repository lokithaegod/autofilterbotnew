package core

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/index"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/Jisin0/autofilterbot/pkg/env"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

const deletionPrefix = "queue_delete|"

type queuedDeletion struct {
	sourceID, postID, promptID int64
	file                       model.File
	expires                    time.Time
	running, sourceDeleted     bool
}

var deletionQueue = struct {
	sync.Mutex
	items map[string]*queuedDeletion
}{items: make(map[string]*queuedDeletion)}

func deletionQueueChannel() int64 {
	ids := env.Int64s("DELETE_QUEUE_CHANNEL")
	if len(ids) == 1 {
		return ids[0]
	}
	return 0
}

func QueueFileDeletion(bot *gotgbot.Bot, ctx *ext.Context) error {
	m := ctx.Update.ChannelPost
	if m == nil || m.Chat.Id != deletionQueueChannel() {
		return nil
	}
	reply := func(text string) error {
		_, err := m.Reply(bot, text, nil)
		return err
	}
	var sourceID, postID int64
	var username string
	autoDelete := false
	if origin, ok := m.ForwardOrigin.(gotgbot.MessageOriginChannel); ok {
		sourceID, postID, username = origin.Chat.Id, origin.MessageId, origin.Chat.Username
		cutoff, err := strconv.ParseInt(os.Getenv("DELETE_QUEUE_AUTO_FROM"), 10, 64)
		autoDelete = err == nil && cutoff > 0 && m.Date >= cutoff && functions.HasMedia(m)
	} else if path, ok := parseManagedSourceLink(strings.TrimSpace(m.Text)); ok {
		link, err := functions.ParseMessageLink("https://t.me/" + path)
		if err != nil {
			return reply("Use the original Telegram channel post link.")
		}
		chat, err := link.GetChat(bot)
		if err != nil || chat == nil || chat.Type != "channel" {
			return reply("I couldn't resolve the source channel.")
		}
		sourceID, postID, username = chat.Id, link.MessageId, chat.Username
	} else {
		return reply("Forward the original channel post or paste its Telegram post link.")
	}
	if sourceID == m.Chat.Id || sourceID >= 0 || postID <= 0 || postID > 1<<31-1 {
		return reply("Use a valid post from the original source channel.")
	}

	lookup, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
	defer cancel()
	paths := []string{fmt.Sprintf("c/%d/%d", functions.ChatIdToMtproto(sourceID), postID)}
	if username != "" {
		paths = append(paths, fmt.Sprintf("%s/%d", username, postID))
	}
	matches := make(map[string]model.File)
	for _, path := range paths {
		files, err := _app.DB.FindManagedFiles(lookup, "", path, 0)
		if err != nil {
			_app.Log.Warn("deletion queue: source lookup failed", zap.Error(err))
			return reply("I couldn't check the database. Please try again.")
		}
		if len(files) == 9 {
			return reply("Several database entries match that post. No deletion was queued.")
		}
		for _, file := range files {
			if file.ChatId == sourceID {
				matches[file.UniqueId] = file
			}
		}
	}
	if len(matches) != 1 {
		return reply("I couldn't identify exactly one database entry for that source post. No deletion was queued.")
	}
	var file model.File
	for _, match := range matches {
		file = match
	}
	var key [12]byte
	if _, err := rand.Read(key[:]); err != nil {
		return err
	}
	token := hex.EncodeToString(key[:])
	item := &queuedDeletion{sourceID: sourceID, postID: postID, file: file, expires: time.Now().Add(15 * time.Minute)}
	deletionQueue.Lock()
	for key, existing := range deletionQueue.items {
		if !existing.running && !existing.sourceDeleted && time.Now().After(existing.expires) {
			delete(deletionQueue.items, key)
			continue
		}
		if existing.sourceID != sourceID || existing.postID != postID {
			continue
		}
		if autoDelete && existing.sourceDeleted && !existing.running && existing.file.UniqueId == file.UniqueId {
			existing.running = true
			deletionQueue.Unlock()
			return executeQueuedDeletion(bot, key, existing, reply, "Forward the file again to retry database cleanup.")
		}
		deletionQueue.Unlock()
		return reply("A deletion for that source post is already pending.")
	}
	item.running = autoDelete
	deletionQueue.items[token] = item
	deletionQueue.Unlock()
	if autoDelete {
		return executeQueuedDeletion(bot, token, item, reply, "Forward the file again to retry database cleanup.")
	}

	prompt, err := m.Reply(bot, fmt.Sprintf("Delete this source post and its database entry?\n\n%s\nDatabase ID: %s\nSource: https://t.me/%s", file.FileName, file.UniqueId, paths[0]), &gotgbot.SendMessageOpts{
		ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{
			{Text: "Confirm Delete", CallbackData: deletionPrefix + token},
		}}},
	})
	deletionQueue.Lock()
	if err != nil || prompt == nil {
		delete(deletionQueue.items, token)
	} else {
		item.promptID = prompt.MessageId
	}
	deletionQueue.Unlock()
	return err
}

func ConfirmQueuedDeletion(bot *gotgbot.Bot, ctx *ext.Context) error {
	cb := ctx.CallbackQuery
	if cb == nil || cb.Message == nil || cb.Message.GetChat().Id != deletionQueueChannel() || !_app.AuthAdmin(ctx) {
		return nil
	}
	token := strings.TrimPrefix(cb.Data, deletionPrefix)
	deletionQueue.Lock()
	item := deletionQueue.items[token]
	if item == nil || item.promptID != cb.Message.GetMessageId() || (!item.sourceDeleted && time.Now().After(item.expires)) {
		deletionQueue.Unlock()
		_, err := cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Confirmation expired. Forward the source post again.", ShowAlert: true})
		return err
	}
	if item.running {
		deletionQueue.Unlock()
		_, err := cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Deletion is already in progress."})
		return err
	}
	item.running = true
	deletionQueue.Unlock()
	_, _ = cb.Answer(bot, nil)

	report := func(text string) error {
		_, err := bot.SendMessage(cb.Message.GetChat().Id, text, &gotgbot.SendMessageOpts{
			ReplyParameters: &gotgbot.ReplyParameters{MessageId: item.promptID},
		})
		return err
	}
	return executeQueuedDeletion(bot, token, item, report, "Tap Confirm Delete again to retry database cleanup.")
}

func executeQueuedDeletion(bot *gotgbot.Bot, token string, item *queuedDeletion, report func(string) error, retry string) error {
	defer func() {
		deletionQueue.Lock()
		item.running = false
		if item.promptID == 0 && !item.sourceDeleted && deletionQueue.items[token] == item {
			delete(deletionQueue.items, token)
		}
		deletionQueue.Unlock()
	}()

	if !item.sourceDeleted {
		work, cancel := context.WithTimeout(_app.Ctx, 25*time.Second)
		defer cancel()
		ok, err := bot.DeleteMessageWithContext(work, item.sourceID, item.postID, nil)
		var apiErr *gotgbot.TelegramError
		var directErr error
		if errors.As(err, &apiErr) && apiErr.Code == 400 && strings.Contains(strings.ToLower(apiErr.Description), "message can't be deleted") {
			directErr = index.DeleteSourceChannelPost(work, bot.Token, item.sourceID, int32(item.postID))
			err = directErr
			ok = directErr == nil
		}
		if err != nil || !ok {
			_app.Log.Warn("deletion queue: source delete failed", zap.Int64("source_id", item.sourceID), zap.Int64("post_id", item.postID), zap.Error(err))
			if directErr != nil {
				return report(directErr.Error() + ". The database entry was kept.")
			}
			return report("Telegram did not confirm deletion of the source post. The database entry was kept. Check the bot's Delete Messages permission in the source channel.")
		}
		deletionQueue.Lock()
		item.sourceDeleted = true
		deletionQueue.Unlock()
	}

	cleanup, cancel := context.WithTimeout(_app.Ctx, 10*time.Second)
	defer cancel()
	count, err := _app.DB.DeleteQueuedFile(cleanup, item.file)
	if err != nil {
		_app.Log.Warn("deletion queue: database delete failed", zap.Error(err))
		return report("The source post was deleted. The database cleanup failed. " + retry)
	}
	deletionQueue.Lock()
	delete(deletionQueue.items, token)
	deletionQueue.Unlock()
	if item.promptID != 0 {
		_, _, _ = bot.EditMessageReplyMarkup(&gotgbot.EditMessageReplyMarkupOpts{ChatId: deletionQueueChannel(), MessageId: item.promptID})
	}
	return report(fmt.Sprintf("Source post deleted. Database entries removed: %d.", count))
}
