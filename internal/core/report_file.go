package core

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

func ReportFile(bot *gotgbot.Bot, ctx *ext.Context) error {
	cb := ctx.CallbackQuery
	if cb == nil || cb.Message == nil || cb.Message.GetChat().Type != "private" || cb.Message.GetChat().Id != cb.From.Id {
		return nil
	}
	parts := strings.Split(cb.Data, "|")
	if len(parts) != 3 || parts[2] == "" {
		return nil
	}
	reason, id := parts[1], parts[2]
	if reason == "menu" {
		_, _ = cb.Answer(bot, nil)
		_, err := bot.SendMessage(cb.From.Id, "What’s wrong with this file?", &gotgbot.SendMessageOpts{
			ReplyMarkup: premiumButtons(
				gotgbot.InlineKeyboardButton{Text: "Broken file", CallbackData: "reportfile|broken|" + id},
				gotgbot.InlineKeyboardButton{Text: "Wrong episode or file", CallbackData: "reportfile|wrong|" + id},
				gotgbot.InlineKeyboardButton{Text: "Missing Malayalam subtitles", CallbackData: "reportfile|subs|" + id},
			),
		})
		return err
	}
	reasons := map[string]string{"broken": "Broken file", "wrong": "Wrong episode or file", "subs": "Missing Malayalam subtitles"}
	label, ok := reasons[reason]
	if !ok {
		return nil
	}
	var file *model.File
	var err error
	if strings.HasPrefix(id, model.PremiumFilePrefix) {
		work, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
		defer cancel()
		file, err = _app.DB.GetPremiumFile(work, id)
	} else {
		file, err = _app.DB.GetFile(id)
	}
	if err != nil {
		_, answerErr := cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Could not look up the file. Please try again.", ShowAlert: true})
		return answerErr
	}
	report := fmt.Sprintf("File report\n%s\nFile: %s\nFile ID: %s\nReporter ID: %d", label, file.FileName, id, cb.From.Id)
	delivered := false
	for _, admin := range _app.Admins {
		_, err := bot.SendMessage(admin, report, nil)
		delivered = delivered || err == nil
	}
	if !delivered {
		_, err := cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Could not send the report. Please try again.", ShowAlert: true})
		return err
	}
	_, _ = cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Report sent."})
	_, _, err = cb.Message.EditReplyMarkup(bot, &gotgbot.EditMessageReplyMarkupOpts{})
	return err
}
