package core

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

const (
	legacyDownloadPrefix = "checksub|"
	DataPrefixFile       = 'f'
	DataPrefixBatch      = 'b'
	DataPrefixResultPage = 'a'
	DataPrefixRetry      = 'r'
)

// StartCommand handles the start command.
func StartCommand(bot *gotgbot.Bot, ctx *ext.Context) error {
	m := ctx.Message
	user := m.From
	split := ctx.Args()
	if len(split) > 1 && split[1] == demoRef {
		if user == nil || m.Chat.Type != "private" || m.Chat.Id != user.Id || !containsI64(_app.Admins, user.Id) {
			return nil
		}
		return sendDemoReceipt(bot, user.Id)
	}

	go func() {
		err := _app.DB.SaveUser(user.Id)
		if err != nil {
			_app.Log.Warn("start: save user failed", zap.Error(err))
		}
	}()

	if len(split) < 2 {
		return sendRandomWelcome(bot, ctx)
	}

	if split[1] == donationReceiptStart && m.Chat.Type == "private" {
		return openDonationReceipt(bot, user.Id)
	}
	if split[1] == "thisweek" {
		return ThisWeek(bot, ctx)
	}
	if strings.HasPrefix(split[1], weeklyTitlePrefix) {
		return openWeeklyTitle(bot, ctx, strings.TrimPrefix(split[1], weeklyTitlePrefix))
	}
	return sendStartPayload(bot, ctx, m.Chat.Id, split[1])
}

// resumeLegacyDownload keeps old download buttons usable.
func resumeLegacyDownload(bot *gotgbot.Bot, ctx *ext.Context) error {
	callback := ctx.CallbackQuery
	if callback == nil || callback.Message == nil || callback.Message.GetChat().Type != "private" ||
		callback.Message.GetChat().Id != callback.From.Id {
		return nil
	}
	token := strings.TrimPrefix(callback.Data, legacyDownloadPrefix)
	data, err := functions.DecodeStartPayload(token)
	if err != nil || len(data) == 0 || (data[0] != DataPrefixFile && data[0] != DataPrefixBatch && data[0] != DataPrefixResultPage) {
		_, err := callback.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{
			Text: "This download button is invalid. Open the file again from a fresh search.", ShowAlert: true,
		})
		return err
	}
	if len(_app.downloadSubscription) == 0 && data[0] != DataPrefixResultPage {
		_, _ = callback.Answer(bot, nil)
	}
	return sendStartPayload(bot, ctx, callback.From.Id, token)
}

func sendStartPayload(bot *gotgbot.Bot, ctx *ext.Context, chatID int64, payload string) error {

	payload = strings.TrimPrefix(payload, "Retry_")
	bytes, err := functions.DecodeStartPayload(payload)
	if err != nil {
		_app.Log.Warn("start: decode data failed", zap.Error(err))
		return nil
	}

	data := string(bytes)
	if len(data) == 0 {
		_app.Log.Warn("start: decoded an empty deep-link payload")
		return nil
	}

	switch data[0] {
	case DataPrefixResultPage:
		return sendResultPage(bot, ctx, data[1:], payload)
	case DataPrefixFile:
		d, err := autofilter.URLDataFromString(data)
		if err != nil {
			_app.Log.Warn("start: parse sendfile start data failed", zap.Error(err))
			return nil
		}

		var f *model.File
		isPremium := strings.HasPrefix(d.FileUniqueId, model.PremiumFilePrefix)
		if isPremium {
			if chatID <= 0 {
				return nil
			}
			work, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
			defer cancel()
			expiry, lookupErr := _app.DB.PremiumExpiry(work, chatID)
			if lookupErr != nil {
				return lookupErr
			}
			if !expiry.After(time.Now()) {
				if err := _app.DB.SavePremiumFileSelection(work, chatID, payload); err != nil {
					_app.Log.Warn("could not save premium file selection", zap.Error(err))
				}
				return sendDonationDetails(bot, chatID, payload)
			}
			if !_app.downloadSubscription.allowDownload(bot, ctx, payload) {
				return nil
			}
			f, err = _app.DB.GetPremiumFile(work, d.FileUniqueId)
		} else {
			if !_app.downloadSubscription.allowDownload(bot, ctx, payload) {
				return nil
			}
			f, err = _app.DB.GetFile(d.FileUniqueId)
		}
		if err != nil {
			_app.Log.Warn("start: get file failed", zap.Error(err))
			bot.SendMessage(chatID, "<i>📛 I Couldn't File the File You're Looking for, Please Report This to Admins :/</i>", &gotgbot.SendMessageOpts{ParseMode: gotgbot.ParseModeHTML})
			return nil
		}

		var (
			warn    string
			delTime = _app.Config.GetFileAutoDelete()
		)
		if delTime != 0 {
			warn = fmt.Sprintf("<blockquote>⚠️ 𝖳𝗁𝗂𝗌 𝖥𝗂𝗅𝖾 𝖶𝗂𝗅𝗅 𝖻𝖾 𝖠𝗎𝗍𝗈𝗆𝖺𝗍𝗂𝖼𝖺𝗅𝗅𝗒 𝖣𝖾𝗅𝖾𝗍𝖾𝖽 𝗂𝗇 %d 𝖬𝗂𝗇𝗎𝗍𝖾𝗌. 𝖥𝗈𝗋𝗐𝖺𝗋𝖽 𝗂𝗍 𝗍𝗈 𝖠𝗇𝗈𝗍𝗁𝖾𝗋 𝖢𝗁𝖺𝗍 𝗈𝗋 𝖲𝖺𝗏𝖾𝖽 𝖬𝖾𝗌𝗌𝖺𝗀𝖾𝗌.</blockquote>", delTime)
		}

		msg, err := f.Send(bot, chatID, &model.SendFileOpts{
			Caption: _app.FormatText(ctx, _app.Config.GetFileCaption(), map[string]any{
				"file_size": functions.FileSizeToString(f.FileSize),
				"file_name": f.FileName,
				"warn":      warn,
			}),
			Keyboard: [][]gotgbot.InlineKeyboardButton{
				{{Text: "🗑️ ᴅᴇʟᴇᴛᴇ ғɪʟᴇ 🗑️", CallbackData: "close"}},
				{{Text: "⚑ Report a File", CallbackData: "reportfile|menu|" + d.FileUniqueId}},
			},
		})
		if err != nil {
			_app.Log.Warn("start: send file failed", zap.Error(err))
			_, _ = bot.SendMessage(chatID, "Telegram could not deliver this file. You can report it below.", &gotgbot.SendMessageOpts{
				ReplyMarkup: premiumButtons(gotgbot.InlineKeyboardButton{Text: "⚑ Report a File", CallbackData: "reportfile|broken|" + d.FileUniqueId}),
			})
			return nil
		}

		recordActivity(chatID, "file", f.FileName, "")
		if callback := ctx.CallbackQuery; callback != nil && callback.Message != nil &&
			strings.HasPrefix(callback.Data, legacyDownloadPrefix) {
			_, err := bot.DeleteMessage(chatID, callback.Message.GetMessageId(), nil)
			if err != nil {
				_app.Log.Debug("start: could not remove completed Force Subscribe prompt", zap.Error(err))
			}
		}

		if delTime != 0 {
			err = _app.AutoDelete.SaveMessage(msg, time.Minute*time.Duration(delTime))
			if err != nil {
				_app.Log.Warn("start: insert auto delete failed", zap.Error(err))
			}
		}
	case DataPrefixRetry:
		d, err := RetryDataFromString(data)
		if err != nil {
			_app.Log.Warn("start: parse retry data failed", zap.Error(err), zap.String("data", data))
			return nil
		}

		url := fmt.Sprintf("https://t.me/c/%d/%d", functions.ChatIdToMtproto(d.ChatId), d.MessageId)
		text := fmt.Sprintf("<b>𝖯𝗅𝖾𝖺𝗌𝖾 𝖧𝖾𝖺𝖽 𝖡𝖺𝖼𝗄 𝗍𝗈 𝖳𝗁𝖾 𝖢𝗁𝖺𝗍 𝖺𝗇𝖽 𝖳𝗋𝗒 𝖠𝗀𝖺𝗂𝗇 <a href='%s'>» 𝖦𝗈 𝖡𝖺𝖼𝗄</a></b>", url)

		_, err = bot.SendMessage(chatID, text, &gotgbot.SendMessageOpts{
			ReplyMarkup: gotgbot.InlineKeyboardMarkup{
				InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{{Text: "« ɢᴏ ʙᴀᴄᴋ", Url: url}}},
			},
			ParseMode: gotgbot.ParseModeHTML,
		})
		if err != nil {
			_app.Log.Warn("start: send retry msg failed", zap.Error(err))
		}
	case DataPrefixBatch:
		if !_app.downloadSubscription.allowDownload(bot, ctx, payload) {
			return nil
		}
		pm, _ := bot.SendMessage(chatID, "<b>Fetching Media 📥</b>", &gotgbot.SendMessageOpts{ParseMode: gotgbot.ParseModeHTML})

		SendBatch(bot, chatID, data)

		if pm != nil {
			pm.Delete(bot, nil)
		}
	}

	return nil
}
