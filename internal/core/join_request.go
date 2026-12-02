package core

import (
	"github.com/Jisin0/autofilterbot/internal/fsub"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

// HandleJoinRequest approves requests only in configured Force Subscribe channels.
func HandleJoinRequest(bot *gotgbot.Bot, ctx *ext.Context) error {
	request := ctx.ChatJoinRequest
	if request == nil {
		return nil
	}
	for _, channel := range _app.Config.GetFsubChannels() {
		if channel.ID == request.Chat.Id {
			fsub.RecordJoinRequest()
			if _, err := bot.ApproveChatJoinRequest(channel.ID, request.From.Id, nil); err != nil {
				_app.Log.Warn("force subscribe: approve join request failed", zap.Int64("channel_id", channel.ID), zap.Error(err))
			}
			return resumeAfterJoin(bot, request.From)
		}
	}
	return nil
}

func HandleForceSubMembershipUpdate(bot *gotgbot.Bot, ctx *ext.Context) error {
	event := ctx.ChatMember
	if event == nil || event.NewChatMember == nil {
		return nil
	}
	for _, channel := range _app.Config.GetFsubChannels() {
		if channel.ID == event.Chat.Id {
			fsub.RecordMembershipUpdate(ctx.UpdateId, event)
			if fsub.IsJoined(event.NewChatMember) {
				return resumeAfterJoin(bot, event.NewChatMember.GetUser())
			}
			return nil
		}
	}
	return nil
}

func resumeAfterJoin(bot *gotgbot.Bot, user gotgbot.User) error {
	err := deliverPendingDownload(bot, user)
	fsub.RecheckPendingDownload(user.Id, func() {
		if err := deliverPendingDownload(bot, user); err != nil {
			_app.Log.Warn("force subscribe: resume download failed", zap.Error(err))
		}
	})
	return err
}

func deliverPendingDownload(bot *gotgbot.Bot, user gotgbot.User) error {
	payload, err := fsub.TakeVerifiedDownload(bot, _app.Config.GetFsubChannels(), user.Id)
	if err != nil {
		_app.Log.Warn("force subscribe: verify pending download failed", zap.Error(err))
		return nil
	}
	if payload == "" {
		return nil
	}
	// Reuse the private download path, including its live membership gate.
	ctx := ext.NewContext(bot, &gotgbot.Update{Message: &gotgbot.Message{
		From: &user,
		Chat: gotgbot.Chat{Id: user.Id, Type: "private"},
		Text: "/start " + payload,
	}}, nil)
	return sendStartPayload(bot, ctx, user.Id, payload)
}
