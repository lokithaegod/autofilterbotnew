package core

import (
	"context"
	"strconv"
	"time"

	"github.com/Jisin0/autofilterbot/pkg/callbackdata"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

// Navigate handles the navg callback query from autofilter results for pagination.
func Navigate(bot *gotgbot.Bot, ctx *ext.Context) error {
	c := ctx.CallbackQuery

	data := callbackdata.FromString(c.Data)
	if len(data.Args) < 2 {
		c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Error: Not Enough Arguments", ShowAlert: true, CacheTime: fiveHoursInSeconds})
		return nil
	}

	r, ok, err := _app.Cache.Autofilter.Get(data.Args[0])
	if err != nil {
		c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "An Error occurred :\\", ShowAlert: true})
		_app.Log.Warn("navg: result from cache failed", zap.Error(err))
		return nil
	}

	if !ok {
		c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "This Query Has Expired!\nPlease Request Again...", ShowAlert: true, CacheTime: fiveHoursInSeconds})
		return nil
	}

	if r.FromUser != c.From.Id {
		c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "You Can't Use This, Please Ask For Your Own!", ShowAlert: true, CacheTime: fiveHoursInSeconds})
		return nil
	}

	pageIndex, err := strconv.Atoi(data.Args[1])
	if err != nil {
		c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "An Error occurred :\\", ShowAlert: true})
		_app.Log.Warn("navg: parse page index failed", zap.Error(err))
		return nil
	}

	if pageIndex < 0 && len(r.PremiumFiles) > 0 {
		premiumPage := -(pageIndex + 1)
		if c.Message == nil || c.Message.GetChat().Id != r.ChatID || premiumPage >= len(r.PremiumFiles) {
			_, err := c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Result page not found.", ShowAlert: true})
			return err
		}
		unlocked := false
		if c.Message.GetChat().Type == "private" {
			work, cancel := context.WithTimeout(_app.Ctx, 5*time.Second)
			defer cancel()
			expiry, err := _app.DB.PremiumExpiry(work, c.From.Id)
			unlocked = err == nil && expiry.After(time.Now())
		}
		_, _ = c.Answer(bot, nil)
		_, _, err = c.Message.EditReplyMarkup(bot, &gotgbot.EditMessageReplyMarkupOpts{
			ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: premiumSearchKeyboard(r, premiumPage, bot.Username, _app.Config, unlocked)},
		})
		return err
	}

	files := r.Files

	if pageIndex < 0 || pageIndex > len(files)-1 {
		c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "404: Result Page Not Found", ShowAlert: true})
		_app.Log.Warn("navg: result page not found", zap.String("unique_id", r.UniqueId), zap.Int("index", pageIndex))
		return nil
	}

	pageFiles := files[pageIndex]

	var (
		buttons = make([][]gotgbot.InlineKeyboardButton, 0, len(pageFiles)+2)
		chatId  = c.Message.GetChat().Id
	)

	if len(r.AudioSections) == len(files) {
		if len(data.Args) == 4 && data.Args[2] == "alt" {
			offset, parseErr := strconv.Atoi(data.Args[3])
			if parseErr == nil && c.Message != nil && c.Message.GetChat().Id == r.ChatID {
				buttons = alternateKeyboard(r, pageIndex, offset, bot.Username, _app.Config)
			}
			if len(buttons) == 0 {
				c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "No alternate downloads on this page."})
				return nil
			}
		} else {
			buttons = movieAudioKeyboard(r, pageIndex, bot.Username, _app.Config)
		}
	} else {
		if !hasEpisodes(files) {
			buttons = append(buttons, []gotgbot.InlineKeyboardButton{{Text: "🎬 Movie cards", CallbackData: cardsCallback(r.UniqueId, 0)}})
		}
		if groups := freeSeriesGroups(r); len(groups) > 1 {
			buttons = append(buttons, seasonsRow(r.UniqueId))
		} else if len(groups) == 1 && r.ChatID == r.FromUser {
			buttons = append(buttons, followSeriesRow(r.UniqueId, 0))
		}
		buttons = append(buttons, headerRow(r.UniqueId, pageIndex))
		buttons = append(buttons, filterButtons(r.UniqueId)...)
		buttons = append(buttons, searchFileRows(r.UniqueId, r.OriginalLanguage, pageFiles, pageIndex == len(files)-1, chatId, bot.Username, _app.Config)...)
		buttons = append(buttons, premiumAwareFooter(r, len(r.PremiumFiles)+pageIndex))
	}

	_, _, err = c.Message.EditReplyMarkup(bot, &gotgbot.EditMessageReplyMarkupOpts{
		ChatId:    chatId,
		MessageId: c.Message.GetMessageId(),
		ReplyMarkup: gotgbot.InlineKeyboardMarkup{
			InlineKeyboard: buttons,
		},
	})
	if err != nil {
		_app.Log.Warn("navg: edit markup failed", zap.Error(err), zap.String("unique_id", r.UniqueId))
	}

	return nil
}
