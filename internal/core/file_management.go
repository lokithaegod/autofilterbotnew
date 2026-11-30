package core

import (
	"context"
	"fmt"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

const managedPageSize = 8

var sourcePostPath = regexp.MustCompile(`^(?:c/[0-9]+|[a-zA-Z][a-zA-Z0-9_]*)/[1-9][0-9]*$`)

func parseManagedSourceLink(input string) (string, bool) {
	if !strings.Contains(input, "://") {
		input = "https://" + input
	}
	link, err := url.Parse(input)
	if err != nil || link.User != nil || (link.Scheme != "https" && link.Scheme != "http") {
		return "", false
	}
	if !strings.EqualFold(link.Host, "t.me") && !strings.EqualFold(link.Host, "www.t.me") {
		return "", false
	}
	path := strings.Trim(strings.TrimPrefix(link.Path, "/s/"), "/")
	return path, sourcePostPath.MatchString(path)
}

func ManageFiles(bot *gotgbot.Bot, ctx *ext.Context) error {
	if ctx.Message == nil || ctx.Message.From == nil || !privateAdminOnly(bot, ctx) {
		return nil
	}
	_, input, _ := strings.Cut(ctx.Message.Text, " ")
	input = strings.TrimSpace(input)
	source := ""
	page := 1
	command := strings.SplitN(strings.ToLower(ctx.Args()[0]), "@", 2)[0]
	if command == "/deletefile" {
		var valid bool
		source, valid = parseManagedSourceLink(input)
		if !valid {
			_, err := ctx.Message.Reply(bot, "Use /deletefile followed by the original t.me post link.", nil)
			return err
		}
		input = ""
	} else if first, rest, ok := strings.Cut(input, " "); ok && strings.HasPrefix(first, "page:") {
		page, _ = strconv.Atoi(strings.TrimPrefix(first, "page:"))
		input = strings.TrimSpace(rest)
	}
	if page < 1 || page > 63 || (source == "" && (len(input) < 2 || len(input) > 120)) {
		_, err := ctx.Message.Reply(bot, "Use /managefiles followed by the title. For more results use /managefiles page:2 followed by the title.", nil)
		return err
	}
	searchCtx, cancel := context.WithTimeout(_app.Ctx, 15*time.Second)
	defer cancel()
	files, err := _app.DB.FindManagedFiles(searchCtx, input, source, int64((page-1)*managedPageSize))
	if err == nil && len(files) == 0 && source != "" {
		if link, parseErr := functions.ParseMessageLink("https://t.me/" + source); parseErr == nil {
			if chat, chatErr := link.GetChat(bot); chatErr == nil {
				alternate := fmt.Sprintf("c/%d/%d", functions.ChatIdToMtproto(chat.Id), link.MessageId)
				if strings.HasPrefix(source, "c/") && chat.Username != "" {
					alternate = fmt.Sprintf("%s/%d", chat.Username, link.MessageId)
				}
				if alternate != source {
					files, err = _app.DB.FindManagedFiles(searchCtx, "", alternate, 0)
				}
			}
		}
	}
	if err != nil {
		_app.Log.Warn("manage files lookup failed", zap.Error(err))
		_, err = ctx.Message.Reply(bot, "Could not read the index. Try again shortly.", nil)
		return err
	}
	if len(files) == 0 {
		_, err := ctx.Message.Reply(bot, "No indexed entries matched. For older files without a stored post link, use /managefiles followed by the title.", nil)
		return err
	}
	nextPage := len(files) > managedPageSize
	if nextPage {
		files = files[:managedPageSize]
	}
	var rows [][]gotgbot.InlineKeyboardButton
	var labels []string
	for _, f := range files {
		actions := managedFileButtons(f, len(labels)+1)
		if len(actions) == 0 {
			continue
		}
		labels = append(labels, fmt.Sprintf("%d. %s", len(labels)+1, managedFileLabel(f)))
		rows = append(rows, actions)
	}
	if len(rows) == 0 {
		_, err := ctx.Message.Reply(bot, "No matching entries can be managed using Telegram buttons.", nil)
		return err
	}
	message := "Manage indexed files\n\n" + strings.Join(labels, "\n\n")
	if nextPage && source == "" && page < 63 {
		message += fmt.Sprintf("\n\nMore results: /managefiles page:%d %s", page+1, input)
	}
	_, err = ctx.Message.Reply(bot, message, &gotgbot.SendMessageOpts{
		ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows},
	})
	return err
}

func managedFileLabel(f model.File) string {
	name := []rune(sourceFileName(f))
	if len(name) > 140 {
		name = append(name[:139], '…')
	}
	status := ""
	if f.Hidden {
		status = " • Hidden"
	}
	return fmt.Sprintf("%s\n%s • %s%s", string(name), functions.FileSizeToString(f.FileSize), f.FileType, status)
}

func managedFileButtons(f model.File, number int) []gotgbot.InlineKeyboardButton {
	if f.UniqueId == "" || len("managefile|confirm|"+f.UniqueId) > 64 {
		return nil
	}
	action, label := "hide", "Hide"
	if f.Hidden {
		action, label = "undo", "Restore"
	}
	return []gotgbot.InlineKeyboardButton{
		{Text: fmt.Sprintf("%d. %s", number, label), CallbackData: "managefile|" + action + "|" + f.UniqueId},
		{Text: fmt.Sprintf("%d. Delete…", number), CallbackData: "managefile|delete|" + f.UniqueId},
	}
}

func ManageFileCallback(bot *gotgbot.Bot, ctx *ext.Context) error {
	c := ctx.CallbackQuery
	if c == nil || c.Message == nil || !privateAdminOnly(bot, ctx) {
		return nil
	}
	parts := strings.SplitN(c.Data, "|", 3)
	if len(parts) != 3 || parts[2] == "" {
		return nil
	}
	action, id := parts[1], parts[2]
	switch action {
	case "delete":
		lookupCtx, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
		defer cancel()
		file, err := _app.DB.GetManagedFile(lookupCtx, id)
		if err != nil {
			_, err = c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "The file is unavailable. Run /managefiles again.", ShowAlert: true})
			return err
		}
		_, _ = c.Answer(bot, nil)
		_, err = bot.SendMessage(c.From.Id, "Permanently remove this indexed file? The Telegram source post will remain.\n\n"+managedFileLabel(*file), &gotgbot.SendMessageOpts{
			ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{
				{Text: "Confirm deletion", CallbackData: "managefile|confirm|" + id},
				{Text: "Cancel", CallbackData: "managefile|cancel|" + id},
			}}},
		})
		return err
	case "cancel":
		_, err := c.Message.Delete(bot, nil)
		_, _ = c.Answer(bot, nil)
		return err
	case "hide", "undo", "confirm":
		var count int64
		var err error
		label := "Hidden"
		if action == "confirm" {
			if c.Message.GetDate() == 0 || time.Since(time.Unix(c.Message.GetDate(), 0)) > 5*time.Minute {
				_, err := c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Confirmation expired. Open /managefiles again.", ShowAlert: true})
				return err
			}
			count, err = _app.DB.DeleteFile(id)
			label = "Deleted"
		} else {
			count, err = _app.DB.SetFileHidden(id, action == "hide")
			if action == "undo" {
				label = "Restored"
			}
		}
		status := fmt.Sprintf("%s %d indexed record(s).", label, count)
		if err != nil {
			_app.Log.Warn("manage file update failed", zap.Error(err))
			status = fmt.Sprintf("Database error after processing %d record(s). Search again to check the current state.", count)
		} else if count == 0 {
			if action == "confirm" {
				status = "No matching indexed entry remains."
			} else {
				status = "No file visibility changed. Search again to see its current state."
			}
		}
		if action == "confirm" {
			_, _, _ = c.Message.EditReplyMarkup(bot, &gotgbot.EditMessageReplyMarkupOpts{})
		}
		if action == "hide" && count > 0 {
			_, _ = c.Answer(bot, nil)
			_, err := bot.SendMessage(c.From.Id, status, &gotgbot.SendMessageOpts{
				ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{
					{Text: "Undo hide", CallbackData: "managefile|undo|" + id},
				}}},
			})
			return err
		}
		_, err = c.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: status, ShowAlert: true})
		return err
	}
	return nil
}
