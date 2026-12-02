package core

import (
	"github.com/Jisin0/autofilterbot/internal/fsub"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

// HandleJoinRequest records recent requests for channels in Request Approval mode.
func HandleJoinRequest(bot *gotgbot.Bot, ctx *ext.Context) error {
	if ctx.ChatJoinRequest == nil {
		return nil
	}
	for _, channel := range _app.Config.GetFsubChannels() {
		if channel.ID == ctx.ChatJoinRequest.Chat.Id {
			fsub.RecordJoinRequest()
			if channel.CreatesJoinRequest {
				fsub.RememberJoinRequest(channel.ID, ctx.ChatJoinRequest.From.Id, ctx.ChatJoinRequest.Date)
			}
			break
		}
	}
	return nil
}
