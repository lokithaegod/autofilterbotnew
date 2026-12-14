package core

import (
	"context"
	"fmt"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

func premiumSearchRows(ctx context.Context, bot *gotgbot.Bot, userID int64, search movieSearch) ([][]gotgbot.InlineKeyboardButton, error) {
	expiry, err := _app.DB.PremiumExpiry(ctx, userID)
	if err != nil || !expiry.After(time.Now()) {
		return nil, err
	}
	cursor, err := _app.DB.SearchPremiumFiles(ctx, search.title, search.year, 100)
	if err != nil {
		return nil, err
	}
	defer cursor.Close(ctx)
	pages, err := collectSearchFiles(ctx, cursor, 10, 10, search.audio, _app.DB.FindTamilDubCaptionTags, false)
	if err != nil || len(pages) == 0 {
		return nil, err
	}
	autofilter.SortSearchResults(pages, search.title)
	rows := [][]gotgbot.InlineKeyboardButton{{{Text: "⭐ Premium Malayalam Muxed Files", CallbackData: "ignore"}}}
	return append(rows, pages[0].Process(userID, bot.Username, premiumButtonOptions{_app.Config})...), nil
}

func sendPremiumJoinLink(bot *gotgbot.Bot, userID int64) error {
	ctx, cancel := context.WithTimeout(_app.Ctx, 12*time.Second)
	defer cancel()
	expiry, err := _app.DB.PremiumExpiry(ctx, userID)
	if err != nil || !expiry.After(time.Now()) {
		_, err := bot.SendMessage(userID, "An active premium membership is required to join.", nil)
		return err
	}
	_, err = bot.UnbanChatMemberWithContext(ctx, model.PremiumChannelID, userID,
		&gotgbot.UnbanChatMemberOpts{OnlyIfBanned: true})
	if err != nil {
		return fmt.Errorf("could not prepare premium channel access")
	}
	link, err := bot.CreateChatInviteLinkWithContext(ctx, model.PremiumChannelID, &gotgbot.CreateChatInviteLinkOpts{
		CreatesJoinRequest: true, ExpireDate: min(expiry.Unix(), time.Now().Add(15*time.Minute).Unix()),
	})
	if err != nil {
		return fmt.Errorf("could not create a premium channel join link")
	}
	_, err = bot.SendMessage(userID, "Open the link to request access from this Telegram account.", &gotgbot.SendMessageOpts{
		ReplyMarkup: premiumButtons(gotgbot.InlineKeyboardButton{Text: "Request to Join", Url: link.InviteLink}),
	})
	return err
}

func premiumChannelJoin(bot *gotgbot.Bot, update *ext.Context) error {
	request := update.ChatJoinRequest
	if request == nil || request.Chat.Id != model.PremiumChannelID {
		return nil
	}
	ctx, cancel := context.WithTimeout(_app.Ctx, 12*time.Second)
	defer cancel()
	active, err := _app.DB.TrackPremiumAdmission(ctx, request.From.Id, time.Now())
	if err != nil {
		return err
	}
	if !active {
		_, err := bot.DeclineChatJoinRequestWithContext(ctx, request.Chat.Id, request.From.Id, nil)
		return err
	}
	_, err = bot.ApproveChatJoinRequestWithContext(ctx, request.Chat.Id, request.From.Id, nil)
	return err
}

func removeExpiredPremiumMembers(ctx context.Context, bot *gotgbot.Bot) {
	ticker := time.NewTicker(time.Minute)
	defer ticker.Stop()
	for {
		work, cancel := context.WithTimeout(ctx, 50*time.Second)
		now := time.Now()
		ids, err := _app.DB.ExpiredPremiumAdmissions(work, now)
		if err != nil {
			_app.Log.Warn("could not list expired premium memberships")
		}
		for _, userID := range ids {
			expiry, err := _app.DB.PremiumExpiry(work, userID)
			if err != nil || expiry.After(time.Now()) {
				continue
			}
			ok, err := bot.BanChatMemberWithContext(work, model.PremiumChannelID, userID, nil)
			if err != nil || !ok {
				_app.Log.Warn("could not remove expired premium member", zap.Int64("user_id", userID))
				continue
			}
			if err := _app.DB.ClearExpiredPremiumAdmission(work, userID, now); err != nil {
				_app.Log.Warn("could not clear expired premium admission", zap.Int64("user_id", userID))
			}
		}
		cancel()
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

type premiumButtonOptions struct {
	autofilter.ProcessFilesOptions
}

func (premiumButtonOptions) GetSizeButton() bool { return false }
