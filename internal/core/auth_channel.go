package core

import (
	"context"
	"fmt"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/index"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

type downloadSubscription []*subscriptionChannel

type subscriptionChannel struct {
	channelID int64
	inviteMu  sync.Mutex
	inviteURL string
}

func parseAuthChannels(value string) (downloadSubscription, error) {
	var channels downloadSubscription
	seen := make(map[int64]bool)
	for _, field := range strings.Split(strings.TrimSpace(value), ",") {
		field = strings.TrimSpace(field)
		if field == "" && strings.TrimSpace(value) == "" {
			return nil, nil
		}
		id, err := strconv.ParseInt(field, 10, 64)
		if err != nil || !strings.HasPrefix(field, "-100") || len(field) <= 4 {
			return nil, fmt.Errorf("AUTH_CHANNEL must contain comma-separated Telegram channel IDs starting with -100")
		}
		if !seen[id] {
			channels = append(channels, &subscriptionChannel{channelID: id})
			seen[id] = true
		}
	}
	return channels, nil
}

func (s *subscriptionChannel) membership(bot *gotgbot.Bot, userID int64) (gotgbot.ChatMember, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	member, err := bot.GetChatMemberWithContext(ctx, s.channelID, userID, nil)
	if err != nil {
		return nil, err
	}
	if member == nil || member.GetUser().Id != userID {
		return nil, fmt.Errorf("Telegram did not return membership for the requesting account")
	}
	return member, nil
}

func (s *subscriptionChannel) usesDirectLookup() bool {
	return strings.TrimSpace(os.Getenv("AUTH_CHANNEL_DIRECT")) == strconv.FormatInt(s.channelID, 10)
}

func (s *subscriptionChannel) isSubscribed(bot *gotgbot.Bot, userID int64) (bool, error) {
	if s.usesDirectLookup() {
		ctx, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
		defer cancel()
		status, err := index.LookupChannelParticipant(ctx, bot.Token, s.channelID, userID)
		return status == "member" || status == "restricted (is_member: true)", err
	}
	member, err := s.membership(bot, userID)
	if err != nil {
		return false, err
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

func (s *subscriptionChannel) invite(bot *gotgbot.Bot) (string, error) {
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

func (s downloadSubscription) allowDownload(bot *gotgbot.Bot, ctx *ext.Context, token string) bool {
	if len(s) == 0 {
		return true
	}
	if ctx.EffectiveUser == nil || ctx.EffectiveChat == nil {
		return false
	}

	callback := ctx.CallbackQuery
	inPrivate := ctx.EffectiveChat.Type == "private"
	retry := callback != nil && strings.HasPrefix(callback.Data, legacyDownloadPrefix)
	var missing []int
	for i, channel := range s {
		joined, err := channel.isSubscribed(bot, ctx.EffectiveUser.Id)
		if err != nil {
			_app.Log.Warn("download subscription: membership lookup failed", zap.Int64("channel_id", channel.channelID), zap.Error(err))
			text := "Telegram could not verify your membership. Please try again."
			if callback != nil {
				_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: text, ShowAlert: true})
			} else {
				_, _ = bot.SendMessage(ctx.EffectiveChat.Id, text, nil)
			}
			return false
		}
		if !joined {
			missing = append(missing, i)
		}
	}
	if len(missing) == 0 {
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
		_, _ = callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Join the remaining required channels, then tap Try Again.", ShowAlert: true})
		// Older prompts may contain expired invites. Refresh their buttons below.
	}
	rows := make([][]gotgbot.InlineKeyboardButton, 0, len(missing)+1)
	for _, i := range missing {
		channel := s[i]
		invite, err := channel.invite(bot)
		if err != nil {
			_app.Log.Warn("download subscription: could not create invite", zap.Int64("channel_id", channel.channelID), zap.Error(err))
			_, _ = bot.SendMessage(ctx.EffectiveChat.Id, "The join link is unavailable right now. Please try again later.", nil)
			return false
		}
		label := "Join Channel"
		if len(s) > 1 {
			label = fmt.Sprintf("Join Channel %d", i+1)
		}
		rows = append(rows, []gotgbot.InlineKeyboardButton{{Text: label, Url: invite}})
	}

	retryButton := gotgbot.InlineKeyboardButton{Text: "Try Again", Url: deepLink}
	token = functions.NormalizeStartPayload(token)
	if len(legacyDownloadPrefix)+len(token) <= 64 {
		retryButton.Url = ""
		retryButton.CallbackData = legacyDownloadPrefix + token
	}
	markup := gotgbot.InlineKeyboardMarkup{InlineKeyboard: append(rows, []gotgbot.InlineKeyboardButton{retryButton})}
	if retry && callback.Message != nil {
		_, _, err := callback.Message.EditReplyMarkup(bot, &gotgbot.EditMessageReplyMarkupOpts{ReplyMarkup: markup})
		if err == nil || strings.Contains(err.Error(), "message is not modified") {
			return false
		}
	}
	_, _ = bot.SendMessage(ctx.EffectiveChat.Id, "Join the remaining required channels, then tap Try Again to receive your files.", &gotgbot.SendMessageOpts{ReplyMarkup: markup})
	return false
}

// CheckForceSub reports the requesting user's membership in each required channel.
func CheckForceSub(bot *gotgbot.Bot, ctx *ext.Context) error {
	message := ctx.Message
	if message == nil || message.Chat.Type != "private" || message.From == nil {
		return nil
	}
	required := _app.downloadSubscription
	channels := slices.Clone(required)
	diagnostic, err := parseAuthChannels(os.Getenv("AUTH_CHANNEL_DIAGNOSTIC"))
	if err != nil {
		_app.Log.Warn("invalid ForceSub diagnostic channel configuration", zap.Error(err))
	}
	for _, channel := range diagnostic {
		if !slices.ContainsFunc(channels, func(existing *subscriptionChannel) bool {
			return existing.channelID == channel.channelID
		}) {
			channels = append(channels, channel)
		}
	}
	if len(channels) == 0 {
		_, err := message.Reply(bot, "ForceSub is disabled.", nil)
		return err
	}
	var text strings.Builder
	fmt.Fprintf(&text, "ForceSub status for your Telegram account (%d)", message.From.Id)
	for i, channel := range channels {
		if channel.usesDirectLookup() {
			ctx, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
			status, err := index.LookupChannelParticipant(ctx, bot.Token, channel.channelID, message.From.Id)
			cancel()
			if err != nil {
				status = "lookup failed"
			}
			fmt.Fprintf(&text, "\nChannel %d (%d): %s (direct)", i+1, channel.channelID, status)
			continue
		}
		member, err := channel.membership(bot, message.From.Id)
		status := "lookup failed"
		if err != nil {
			_app.Log.Warn("download subscription: diagnostic membership lookup failed", zap.Int64("channel_id", channel.channelID), zap.Error(err))
		} else {
			status = member.GetStatus()
			if restricted, ok := member.(gotgbot.ChatMemberRestricted); ok {
				status = fmt.Sprintf("%s (is_member: %t)", status, restricted.IsMember)
			}
		}
		fmt.Fprintf(&text, "\nChannel %d (%d): %s", i+1, channel.channelID, status)
		if i >= len(required) {
			text.WriteString(" (diagnostic only)")
		}
	}
	_, err = message.Reply(bot, text.String(), nil)
	return err
}
