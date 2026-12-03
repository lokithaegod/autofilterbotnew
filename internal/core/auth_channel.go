package core

import (
	"context"
	"fmt"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

type downloadSubscription struct {
	channelID int64
	inviteMu  sync.Mutex
	inviteURL string
}

func parseAuthChannel(value string) (int64, error) {
	value = strings.TrimSpace(value)
	if value == "" {
		return 0, nil
	}
	id, err := strconv.ParseInt(value, 10, 64)
	if err != nil || !strings.HasPrefix(value, "-100") || len(value) <= 4 {
		return 0, fmt.Errorf("AUTH_CHANNEL must be a numeric Telegram channel ID starting with -100")
	}
	return id, nil
}

func (s *downloadSubscription) isSubscribed(bot *gotgbot.Bot, userID int64) (bool, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	member, err := bot.GetChatMemberWithContext(ctx, s.channelID, userID, nil)
	if err != nil {
		return false, err
	}
	if member == nil || member.GetUser().Id != userID {
		return false, fmt.Errorf("Telegram did not return membership for the requesting account")
	}
	switch status := member.(type) {
	case gotgbot.ChatMemberOwner, gotgbot.ChatMemberAdministrator, gotgbot.ChatMemberMember:
		return true, nil
	case gotgbot.ChatMemberRestricted:
		return status.IsMember, nil
	default:
		return false, nil
	}
}

func (s *downloadSubscription) invite(bot *gotgbot.Bot) (string, error) {
	s.inviteMu.Lock()
	defer s.inviteMu.Unlock()
	if s.inviteURL != "" {
		return s.inviteURL, nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	link, err := bot.CreateChatInviteLinkWithContext(ctx, s.channelID, &gotgbot.CreateChatInviteLinkOpts{Name: "Required channel"})
	if err != nil {
		return "", err
	}
	if link == nil || link.InviteLink == "" || link.CreatesJoinRequest {
		return "", fmt.Errorf("Telegram did not return a direct join link")
	}
	s.inviteURL = link.InviteLink
	return s.inviteURL, nil
}

func (s *downloadSubscription) allowDownload(bot *gotgbot.Bot, ctx *ext.Context, token string) bool {
	if s.channelID == 0 {
		return true
	}
	if ctx.EffectiveUser == nil || ctx.EffectiveChat == nil {
		return false
	}

	callback := ctx.CallbackQuery
	inPrivate := ctx.EffectiveChat.Type == "private"
	retry := callback != nil && strings.HasPrefix(callback.Data, legacyDownloadPrefix)
	joined, err := s.isSubscribed(bot, ctx.EffectiveUser.Id)
	if err != nil {
		_app.Log.Warn("download subscription: membership lookup failed", zap.Int64("channel_id", s.channelID), zap.Error(err))
		text := "Telegram could not verify your membership. Please try again."
		if callback != nil {
			_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: text, ShowAlert: true})
		} else {
			_, _ = bot.SendMessage(ctx.EffectiveChat.Id, text, nil)
		}
		return false
	}
	if joined {
		if retry {
			_, _ = callback.Answer(bot, nil)
		}
		return true
	}

	deepLink := fmt.Sprintf("https://t.me/%s?start=%s", bot.Username, functions.NormalizeStartPayload(token))
	if !inPrivate {
		if callback != nil {
			_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Url: deepLink})
		} else {
			_, _ = bot.SendMessage(ctx.EffectiveChat.Id, "Open the bot in private to continue.", &gotgbot.SendMessageOpts{
				ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{{Text: "Open Bot to Join", Url: deepLink}}}},
			})
		}
		return false
	}
	if retry {
		_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Join the required channel, then tap Try Again.", ShowAlert: true})
		// Older prompts may contain expired invites. Refresh their buttons below.
	}
	invite, err := s.invite(bot)
	if err != nil {
		_app.Log.Warn("download subscription: could not create invite", zap.Int64("channel_id", s.channelID), zap.Error(err))
		_, _ = bot.SendMessage(ctx.EffectiveChat.Id, "The join link is unavailable right now. Please try again later.", nil)
		return false
	}

	retryButton := gotgbot.InlineKeyboardButton{Text: "Try Again", Url: deepLink}
	token = functions.NormalizeStartPayload(token)
	if len(legacyDownloadPrefix)+len(token) <= 64 {
		retryButton.Url = ""
		retryButton.CallbackData = legacyDownloadPrefix + token
	}
	markup := gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{
		{{Text: "Join Channel", Url: invite}},
		{retryButton},
	}}
	if retry && callback.Message != nil {
		_, _, err := callback.Message.EditReplyMarkup(bot, &gotgbot.EditMessageReplyMarkupOpts{ReplyMarkup: markup})
		if err == nil || strings.Contains(err.Error(), "message is not modified") {
			return false
		}
	}
	_, _ = bot.SendMessage(ctx.EffectiveChat.Id, "Join the required channel, then tap Try Again to receive your files.", &gotgbot.SendMessageOpts{ReplyMarkup: markup})
	return false
}
