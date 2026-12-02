package fsub

import (
	"fmt"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/button"
	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/Jisin0/autofilterbot/internal/format"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"

	pkgerrors "github.com/pkg/errors"
)

type appPreview interface {
	GetConfig() *config.Config
	GetLog() *zap.Logger
	BasicMessageValues(ctx *ext.Context, extraValues ...map[string]any) map[string]string
}

func CheckFsub(app appPreview, bot *gotgbot.Bot, ctx *ext.Context) (bool, error) {
	metricsChecks.Add(1)
	var (
		userID int64
		chatID int64
	)

	switch {
	case ctx.Message != nil && ctx.Message.From != nil:
		userID = ctx.Message.From.Id
		chatID = ctx.Message.Chat.Id
	case ctx.CallbackQuery != nil:
		userID = ctx.CallbackQuery.From.Id
		chatID = ctx.CallbackQuery.From.Id
	case ctx.InlineQuery != nil:
		userID = ctx.InlineQuery.From.Id
		chatID = ctx.InlineQuery.From.Id
	}

	if userID <= 0 {
		return false, fmt.Errorf("force subscribe: missing requesting user")
	}
	callback := ctx.CallbackQuery
	isCheck := callback != nil && strings.HasPrefix(callback.Data, CheckCallbackPrefix)
	channels := app.GetConfig().GetFsubChannels()
	notJoined, err := missingChannels(bot, channels, userID)
	if isCheck && err == nil && len(notJoined) > 0 {
		// A direct join can reach the Telegram app before GetChatMember
		// reflects it. Recheck every channel before sending the file.
		time.Sleep(time.Second)
		notJoined, err = missingChannels(bot, channels, userID)
	}
	if err != nil {
		metricsErrors.Add(1)
		if isCheck {
			_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Could not verify membership. Please try again.", ShowAlert: true})
			return false, err
		}
		// Never send files if Telegram membership or the database cannot be checked.
		if ctx.InlineQuery != nil {
			uncached := int64(0)
			_, _ = ctx.InlineQuery.Answer(bot, []gotgbot.InlineQueryResult{}, &gotgbot.AnswerInlineQueryOpts{CacheTime: &uncached})
		} else {
			_, _ = bot.SendMessage(chatID, "⚠️ Unable to verify channel membership right now. Please try again later.", nil)
		}
		return false, pkgerrors.Wrap(err, "fsub: ")
	}

	if len(notJoined) == 0 {
		metricsPassed.Add(1)
		if isCheck {
			_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Membership verified. Fetching files…"})
		}
		return true, nil
	}

	metricsBlocked.Add(1)
	btns := make([][]gotgbot.InlineKeyboardButton, 0, len(notJoined)+1)
	for _, channel := range notJoined {
		title := strings.TrimSpace(channel.Title)
		if title == "" {
			title = fmt.Sprintf("channel %d", channel.ID)
		}
		label := "📢 Join "
		if channel.CreatesJoinRequest {
			label = "📢 Request to join "
		}
		btns = append(btns, []gotgbot.InlineKeyboardButton{{Text: label + title, Url: channel.InviteLink}})
	}

	text := format.KeyValueFormat(app.GetConfig().GetFsubText(), app.BasicMessageValues(ctx))
	for _, channel := range notJoined {
		if channel.CreatesJoinRequest {
			text += "\n\nSend the join request, then tap Try Again. You can receive files while the request awaits approval."
			break
		}
	}

	retryButton := gotgbot.InlineKeyboardButton{Text: "♻️ Try Again"}

	switch {
	case ctx.Message != nil:
		// Retain the original deep-link payload if one was supplied. Never index
		// Args()[1] on /start without an argument.
		args := ctx.Args()
		retryButton.Url = RetryDeepLink(bot.Username, args)
		if ctx.Message.Chat.Type == "private" && len(args) > 1 {
			token := functions.NormalizeStartPayload(strings.TrimPrefix(args[1], "Retry_"))
			if token != "" && len(CheckCallbackPrefix)+len(token) <= 64 {
				retryButton.CallbackData = CheckCallbackPrefix + token
				retryButton.Url = ""
			}
		}
	case ctx.CallbackQuery != nil:
		retryButton.CallbackData = ctx.CallbackQuery.Data
	case ctx.InlineQuery != nil:
		retryButton.SwitchInlineQueryCurrentChat = &ctx.InlineQuery.Query
	}

	metricsJoinPrompts.Add(1)
	btns = append(btns,
		[]gotgbot.InlineKeyboardButton{
			button.Close(userID),
			retryButton,
		})

	if ctx.InlineQuery != nil {
		retryCacheTime := int64(5)
		_, err := ctx.InlineQuery.Answer(bot, []gotgbot.InlineQueryResult{gotgbot.InlineQueryResultArticle{
			Id:    "retry",
			Title: "Join My Channels First 👇",
			InputMessageContent: gotgbot.InputTextMessageContent{
				MessageText: text,
				ParseMode:   gotgbot.ParseModeHTML,
			},
			ReplyMarkup: &gotgbot.InlineKeyboardMarkup{InlineKeyboard: btns},
		}},
			&gotgbot.AnswerInlineQueryOpts{
				CacheTime: &retryCacheTime,
			})

		return false, pkgerrors.Wrap(err, "fsub: failed to answer inline query: ")
	}

	if isCheck && callback.Message != nil && callback.Message.GetChat().Id == chatID {
		channelIDs := make([]int64, 0, len(notJoined))
		for _, channel := range notJoined {
			channelIDs = append(channelIDs, channel.ID)
		}
		app.GetLog().Info("force subscribe: retry blocked by live membership check", zap.Int64s("missing_channel_ids", channelIDs))
		_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{
			Text:      "Telegram still reports a missing membership. Send /checkfsub in this chat to see which channel and check your status.",
			ShowAlert: true,
		})
		_, _, err = bot.EditMessageReplyMarkup(&gotgbot.EditMessageReplyMarkupOpts{
			ChatId: chatID, MessageId: callback.Message.GetMessageId(),
			ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: btns},
		})
		if err == nil || strings.Contains(err.Error(), "message is not modified") {
			return false, nil
		}
	}

	_, err = bot.SendMessage(chatID,
		text,
		&gotgbot.SendMessageOpts{
			ParseMode:   gotgbot.ParseModeHTML,
			ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: btns},
		},
	)

	return false, pkgerrors.Wrap(err, "fsub: send fsub message failed: ")
}

// RetryDeepLink keeps the original payload intact. A Retry_ prefix lets
// /start count actual retry visits without relying on user identifiers.
// Telegram start parameters cannot exceed 64 characters.
func RetryDeepLink(username string, args []string) string {
	if len(args) < 2 || args[1] == "" {
		return fmt.Sprintf("https://t.me/%s?start", username)
	}
	raw := functions.NormalizeStartPayload(strings.TrimPrefix(args[1], "Retry_"))
	if len(raw)+len("Retry_") <= 64 {
		return fmt.Sprintf("https://t.me/%s?start=Retry_%s", username, raw)
	}
	return fmt.Sprintf("https://t.me/%s?start=%s", username, raw)
}

const CheckCallbackPrefix = "checksub|"
