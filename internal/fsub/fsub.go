package fsub

import (
	"errors"
	"fmt"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/button"
	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/format"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"

	pkgerrors "github.com/pkg/errors"
)

// FsubChannel is a single force sub channel.
type FsubChannel struct {
	model.Channel
}

// IsMember verifies current channel membership with Telegram.
func IsMember(bot *gotgbot.Bot, chatId, userId int64) (bool, error) {
	member, err := bot.GetChatMember(chatId, userId, nil)
	if err != nil {
		if strings.Contains(err.Error(), "user not found") {
			return false, nil
		}

		return false, fmt.Errorf("fsub: failed to get chat member: %w", err)
	}

	if member == nil {
		return false, fmt.Errorf("fsub: Telegram returned no membership state")
	}
	if recent, exists := recentMembershipUpdates.Load(membershipKey{chatId, userId}); exists && !recent.(membershipUpdate).joined {
		return false, nil
	}
	return isJoined(member), nil
}

func isJoined(member gotgbot.ChatMember) bool {
	switch m := member.(type) {
	case gotgbot.ChatMemberOwner, gotgbot.ChatMemberAdministrator, gotgbot.ChatMemberMember:
		return true
	case gotgbot.ChatMemberRestricted:
		return m.IsMember
	default:
		return false
	}
}

// GetNotMemberOrRequest requires current verified membership in every channel.
// Historical join-request records are deliberately ignored: they do not prove
// the request is still pending and must never bypass ForceSub.
func GetNotMemberOrRequest(bot *gotgbot.Bot, db *mongo.Client, f []model.Channel, userId int64) ([]model.Channel, error) {
	_ = db // Kept in the signature to avoid changing existing integrations.
	var errs []error
	missing := make([]model.Channel, 0, len(f))
	for _, channel := range f {
		metricsMembershipChecks.Add(1)
		joined, err := IsMember(bot, channel.ID, userId)
		if err != nil {
			metricsMembershipErrors.Add(1)
			errs = append(errs, fmt.Errorf("channel %d: %w", channel.ID, err))
			continue
		}
		if !joined {
			missing = append(missing, channel)
		}
	}
	return missing, errors.Join(errs...)
}

type appPreview interface {
	GetDB() *mongo.Client
	GetConfig() *config.Config
	GetLog() *zap.Logger
	BasicMessageValues(ctx *ext.Context, extraValues ...map[string]any) map[string]string
}

// CheckFsub checks wether the user has joined or sent a join request to all force subscribe channels.
// The user is sent a message directing them to join the required channels.
//
// Returns boolean indicating whether the user has joined all channels and error indicating an API or Db request error.
//
// NOTE: true will be returned incase of an error.
func CheckFsub(app appPreview, bot *gotgbot.Bot, ctx *ext.Context) (bool, error) {
	metricsChecks.Add(1)
	var (
		userID int64
		chatID int64
	)

	switch {
	case ctx.Message != nil:
		userID = ctx.Message.From.Id
		chatID = ctx.Message.Chat.Id
	case ctx.CallbackQuery != nil:
		userID = ctx.CallbackQuery.From.Id
		chatID = ctx.CallbackQuery.From.Id
	case ctx.InlineQuery != nil:
		userID = ctx.InlineQuery.From.Id
		chatID = ctx.InlineQuery.From.Id
	}

	callback := ctx.CallbackQuery
	isDownloadCallback := callback != nil && strings.HasPrefix(callback.Data, RetryCallbackPrefix)
	notJoined, err := GetNotMemberOrRequest(bot, app.GetDB(), app.GetConfig().GetFsubChannels(), userID)
	if err != nil {
		metricsErrors.Add(1)
		if isDownloadCallback {
			_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Telegram could not verify your membership. Tap Get Files to try again.", ShowAlert: true})
			return false, pkgerrors.Wrap(err, "fsub: ")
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
		if isDownloadCallback {
			_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Membership verified. Fetching your files…"})
		}
		metricsPassed.Add(1)
		pendingDownloadPrompts.Delete(userID)
		return true, nil
	}

	metricsBlocked.Add(1)

	btns := make([][]gotgbot.InlineKeyboardButton, 0, len(notJoined)+1)
	pendingApproval := false
	for i, channel := range notJoined {
		name := strings.TrimSpace(channel.Title)
		if name == "" {
			name = fmt.Sprintf("channel %d", i+1)
		}
		label := "Join " + name
		if channel.CreatesJoinRequest {
			label = "Request to join " + name
			pendingApproval = true
		}
		btns = append(btns, []gotgbot.InlineKeyboardButton{{Text: label, Url: channel.InviteLink}})
	}

	text := format.KeyValueFormat(app.GetConfig().GetFsubText(), app.BasicMessageValues(ctx))
	if pendingApproval {
		text += "\n\nSend the join request using the button below. The bot will try to approve it automatically."
	}

	if isDownloadCallback {
		feedback := "Telegram still shows a required channel as missing. Join using the links on this message, then tap Get Files."
		if pendingApproval {
			feedback = "Telegram has not verified all memberships yet. Use the remaining join links and try Get Files again if needed."
		}
		_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: feedback, ShowAlert: true})
	}

	downloadButton := gotgbot.InlineKeyboardButton{Text: getFilesLabel}
	var pendingPayload string

	switch {
	case ctx.Message != nil:
		// Retain the original deep-link payload if one was supplied. Never index
		// Args()[1] on /start without an argument.
		args := ctx.Args()
		if len(args) > 1 && ctx.Message.Chat.Type == "private" {
			pendingPayload = strings.TrimPrefix(args[1], "Retry_")
		}
		downloadButton.CallbackData = RetryCallbackData(args)
		if ctx.Message.Chat.Type != "private" || downloadButton.CallbackData == "" {
			downloadButton.CallbackData = ""
			downloadButton.Url = RetryDeepLink(bot.Username, args)
		}
	case ctx.CallbackQuery != nil:
		downloadButton.CallbackData = ctx.CallbackQuery.Data
		if isDownloadCallback {
			pendingPayload = strings.TrimPrefix(downloadButton.CallbackData, RetryCallbackPrefix)
		}
	case ctx.InlineQuery != nil:
		downloadButton.SwitchInlineQueryCurrentChat = &ctx.InlineQuery.Query
	}

	metricsJoinPrompts.Add(1)
	btns = append(btns,
		[]gotgbot.InlineKeyboardButton{
			button.Close(userID),
			downloadButton,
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

	markup := gotgbot.InlineKeyboardMarkup{InlineKeyboard: btns}
	if c := ctx.CallbackQuery; c != nil && c.Message != nil &&
		c.Message.GetChat().Type == "private" && c.Message.GetChat().Id == userID &&
		strings.HasPrefix(downloadButton.CallbackData, RetryCallbackPrefix) {
		messageID := c.Message.GetMessageId()
		_, _, err := bot.EditMessageText(text, &gotgbot.EditMessageTextOpts{
			ChatId: userID, MessageId: messageID, ParseMode: gotgbot.ParseModeHTML, ReplyMarkup: markup,
		})
		if err == nil || strings.Contains(err.Error(), "message is not modified") {
			if pendingPayload != "" {
				rememberDownloadPrompt(userID, pendingPayload)
			}
			return false, nil
		}
	}

	prompt, err := bot.SendMessage(chatID,
		text,
		&gotgbot.SendMessageOpts{
			ParseMode:   gotgbot.ParseModeHTML,
			ReplyMarkup: markup,
		},
	)

	if err == nil && prompt != nil && chatID == userID && pendingPayload != "" {
		rememberDownloadPrompt(userID, pendingPayload)
	}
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

const RetryCallbackPrefix = "fsubretry|"

// RetryCallbackData retains the exact download token in private chats when it
// fits Telegram's callback size limit.
func RetryCallbackData(args []string) string {
	if len(args) < 2 {
		return ""
	}
	token := strings.TrimPrefix(args[1], "Retry_")
	if token == "" || len(token)+len(RetryCallbackPrefix) > 64 {
		return ""
	}
	return RetryCallbackPrefix + token
}
