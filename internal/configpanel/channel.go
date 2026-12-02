package configpanel

import (
	"fmt"
	"slices"
	"strconv"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/Jisin0/autofilterbot/pkg/conversation"
	"github.com/Jisin0/autofilterbot/pkg/panel"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/pkg/errors"
	"go.uber.org/zap"
)

// ChannelFieldOpts provides optional parameters to ChannelField.
type ChannelFieldOpts struct {
	// Description for the field.
	Description string
	// Maximum number of channels allowed.
	MaxAmount int
	// Indicates whether the user should be asked if a request invite link should be generated.
	AllowRequestInvite bool
}

func ChannelField(app AppPreview, fieldName string, opts ChannelFieldOpts) panel.CallbackFunc {
	return func(ctx *panel.Context) (string, [][]gotgbot.InlineKeyboardButton, error) {
		var (
			op   string
			data = ctx.CallbackData
		)

		if len(data.Args) != 0 {
			op = data.Args[0]
		}

		currentChannels := slices.Clone(app.GetConfig().GetFsubChannels())
		saveChannels := func() error {
			if err := app.GetDB().UpdateConfig(ctx.Bot.Id, config.FieldNameFsub, currentChannels); err != nil {
				return errors.Wrap(err, "save Force Subscribe channels")
			}
			app.RefreshConfig()
			return nil
		}

		switch op {
		case OperationDelete:
			if len(data.Args) < 2 {
				return "", nil, errors.New("configpanel: channel: insufficient data for delete operation")
			}

			channelID, err := strconv.ParseInt(data.Args[1], 10, 64)
			if err != nil {
				return "", nil, err
			}

			for i, c := range currentChannels {
				if c.ID == channelID {
					currentChannels = slices.Delete(currentChannels, i, i+1)

					if err := saveChannels(); err != nil {
						return "", nil, err
					}

					return fieldName + " Channel was Deleted Successfully ✅", nil, nil
				}
			}

			return fieldName + " Channel to Delete Was not Found 🫤", nil, nil
		case OperationReset:
			conv := conversation.NewConversatorFromUpdate(ctx.Bot, ctx.Update.Update)

			m, err := conv.Ask(app.GetContext(), "Are you sure you want to delete all Channels? (y/N)", nil)
			if err != nil {
				return "", nil, errors.Wrap(err, "configpanel: channel: send reset confirmation message failed")
			}

			if strings.ToLower(m.Text) != "y" {
				return "Reset Operation Cancelled!", nil, nil
			}

			if err := app.GetDB().ResetConfig(ctx.Bot.Id, config.FieldNameFsub); err != nil {
				return "", nil, errors.Wrap(err, "reset Force Subscribe channels")
			}
			app.RefreshConfig()

			return fieldName + " Channels Have Been Reset Succesfully ✅", nil, nil
		case OperationSet:

			chatIDStr, _ := data.GetArg(1)
			chatID, _ := strconv.ParseInt(chatIDStr, 10, 64)

			if chatID == 0 {
				conv := conversation.NewConversatorFromUpdate(ctx.Bot, ctx.Update.Update)

				m, err := conv.Ask(app.GetContext(), "Please Forward a Post from the Channel (with quotes) or Send the Chat id in the Format -100xxxxxxx: ", nil)
				if err != nil {
					return "", nil, errors.Wrap(err, "configpanel: channel: send channel request message failed")
				}

				if m.ForwardOrigin != nil {
					if f, ok := m.ForwardOrigin.(gotgbot.MessageOriginChannel); ok {
						chatID = f.Chat.Id
					}
				} else {
					chatID, _ = strconv.ParseInt(strings.TrimSpace(m.Text), 10, 64)
				}
			}

			if chatID == 0 {
				return "Message was not forwarded from a channel nor contains a channel ID!", nil, nil
			}

			chat, err := ctx.Bot.GetChat(chatID, nil)
			if err != nil {
				return "", nil, err
			}

			channelIndex := slices.IndexFunc(currentChannels, func(channel model.Channel) bool {
				return channel.ID == chat.Id
			})
			if channelIndex == -1 && opts.MaxAmount != 0 && len(currentChannels) >= opts.MaxAmount {
				return "Channel limit reached.", nil, nil
			}

			var isRequest bool

			if s, ok := data.GetArg(2); ok {
				isRequest, err = strconv.ParseBool(s)
				if err != nil {
					return "", nil, errors.Wrap(err, "configpanel: channel: failed to parse 'is request' arg")
				}
			} else if opts.AllowRequestInvite {
				return "<b>Choose how users join this channel</b> \n\nDirect Join lets users join immediately. Request Approval requires a channel admin to approve each request.",
					[][]gotgbot.InlineKeyboardButton{{
						{Text: "Request Approval", CallbackData: data.RemoveArgs().AddArgs(OperationSet, fmt.Sprint(chatID), "1").ToString()},
						{Text: "Direct Join", CallbackData: data.RemoveArgs().AddArgs(OperationSet, fmt.Sprint(chatID), "0").ToString()},
					}},
					nil
			}

			link, err := ctx.Bot.CreateChatInviteLink(chat.Id, &gotgbot.CreateChatInviteLinkOpts{Name: fieldName, CreatesJoinRequest: isRequest})
			if err != nil {
				app.GetLog().Debug("configpanel: channel: failed to generate invite link", zap.Int64("id", chat.Id), zap.Error(err))
				return "Failed to Create Invite Link. Please Make Sure the bot has Permissions to Add Users", nil, nil
			}

			channel := model.Channel{
				ID: chat.Id, Title: chat.Title, InviteLink: link.InviteLink,
				CreatesJoinRequest: link.CreatesJoinRequest,
			}
			if channelIndex == -1 {
				currentChannels = append(currentChannels, channel)
			} else {
				currentChannels[channelIndex] = channel
			}
			if err := saveChannels(); err != nil {
				return "", nil, err
			}
			mode := "Direct Join"
			if channel.CreatesJoinRequest {
				mode = "Request Approval"
			}
			return fmt.Sprintf("%s saved with %s ✅", chat.Title, mode), nil, nil
		case OperationRefresh:
			if len(data.Args) < 2 {
				return "", nil, errors.New("configpanel: channel: insufficient data for refresh operation")
			}

			channelID, err := strconv.ParseInt(data.Args[1], 10, 64)
			if err != nil {
				return "", nil, err
			}

			chat, err := ctx.Bot.GetChat(channelID, nil)
			if err != nil {
				return "", nil, err
			}

			var (
				channel      model.Channel
				channelIndex *int
			)

			for i, c := range currentChannels {
				if c.ID != channelID {
					continue
				}

				channel = c
				channelIndex = &i
			}

			if channelIndex == nil {
				return "Channel was not found in saved channels!", nil, nil
			}

			link, err := ctx.Bot.CreateChatInviteLink(chat.Id, &gotgbot.CreateChatInviteLinkOpts{Name: fieldName, CreatesJoinRequest: channel.CreatesJoinRequest})
			if err != nil {
				app.GetLog().Debug("configpanel: channel: failed to generate invite link", zap.Int64("id", chat.Id), zap.Error(err))
				return "Failed to Create Invite Link. Please Make Sure the bot has Permissions to Add Users", nil, nil
			}

			currentChannels[*channelIndex].Title = chat.Title
			currentChannels[*channelIndex].InviteLink = link.InviteLink
			currentChannels[*channelIndex].CreatesJoinRequest = link.CreatesJoinRequest

			if err := saveChannels(); err != nil {
				return "", nil, err
			}

			return "Channel Information has been Updated Successfully ✅", nil, nil
		default:
			var s strings.Builder

			if opts.Description != "" {
				s.WriteString("ℹ️ <i>" + opts.Description + "</i>\n\n")
			}

			s.WriteString(`<b><u>Options</u></b>
<b>Refresh</b> - Refresh channel information (title and invite link)
<b>Add</b> - Add a new channel
<b>Delete</b> - Delete a single channel.
<b>Reset</b> - Reset to default`)

			if opts.MaxAmount != 0 {
				s.WriteString(fmt.Sprintf("\n\n<b>🗒️ Upto %d channel(s) can be added.</b>", opts.MaxAmount))
			}

			var keybaord [][]gotgbot.InlineKeyboardButton

			for _, c := range currentChannels {
				keybaord = append(keybaord, []gotgbot.InlineKeyboardButton{{Text: c.Title, Url: c.InviteLink}})
				keybaord = append(keybaord, []gotgbot.InlineKeyboardButton{
					{Text: "🗑️ Delete", CallbackData: ctx.CallbackData.AddArgs(OperationDelete, fmt.Sprint(c.ID)).ToString()},
					{Text: "🔄 Refresh", CallbackData: ctx.CallbackData.AddArgs(OperationRefresh, fmt.Sprint(c.ID)).ToString()},
					{Text: "Join Mode", CallbackData: ctx.CallbackData.AddArgs(OperationSet, fmt.Sprint(c.ID)).ToString()},
				})
			}

			keybaord = append(keybaord, []gotgbot.InlineKeyboardButton{
				{Text: "⏪ Reset", CallbackData: ctx.CallbackData.AddArg(OperationReset).ToString()},
				{Text: "➕ Add", CallbackData: ctx.CallbackData.AddArgs(OperationSet).ToString()},
			})

			return s.String(), keybaord, nil
		}
	}
}
