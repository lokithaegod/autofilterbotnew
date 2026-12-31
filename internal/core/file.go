package core

import (
	"context"
	"errors"
	"fmt"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
 "github.com/Jisin0/autofilterbot/internal/captiontags"
	"github.com/Jisin0/autofilterbot/internal/database"
	"github.com/Jisin0/autofilterbot/internal/functions"
 "github.com/Jisin0/autofilterbot/internal/model"
	"github.com/Jisin0/autofilterbot/pkg/conversation"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

// NewFile handles message updates in any authorized file channels.
func NewFile(bot *gotgbot.Bot, ctx *ext.Context) error {
	m := ctx.EffectiveMessage

	if !functions.HasMedia(m) {
		return nil
	}

	file := functions.FileFromMessage(m)
	if file == nil {
		return nil
	}

	if file.FileName == "" {
		_app.Log.Debug("newfile: empty file name after sanitization", zap.String("file_id", file.FileName), zap.String("file_type", file.FileType))
		return nil
	}

	if file.ChatId == model.PremiumChannelID {
		return _app.DB.SaveFile(file)
	}

    // Caption suitability is an optional overlay on existing movie records.
    // It does not alter filenames, SaveFile semantics, or old database fields.
    // Video documents are recognized using their original Telegram filename,
    // because the movie index strips extensions during ingestion.
    isVideo := m.Video!=nil || (m.Document!=nil && captiontags.IsVideoUpload(m.Document.FileName,false))
    if isVideo && captiontags.IsTagged(m.Caption) {
        name:=file.FileName
        size:=file.FileSize
        if m.Document!=nil{name=m.Document.FileName;size=m.Document.FileSize} else if m.Video!=nil{name=m.Video.FileName;size=m.Video.FileSize}
        if _,err:=_app.DB.SetMalayalamCaptionTagForMedia(file.UniqueId,name,size,true);err!=nil{
            _app.Log.Warn("newfile: failed saving Malayalam caption tag",zap.Error(err))
        }
    }

    // Caption tags are separate overlays. A Tamil Dubbed caption on a newly
    // indexed video can tag its existing ID without modifying movie records.
    if isVideo && captiontags.IsTamilDubbedCaption(m.Caption) {
        name:=file.FileName
        size:=file.FileSize
        if m.Document!=nil{name=m.Document.FileName;size=m.Document.FileSize} else if m.Video!=nil{name=m.Video.FileName;size=m.Video.FileSize}
        if _,err:=_app.DB.SetTamilDubCaptionTagForMedia(file.UniqueId,name,size,true);err!=nil{
            _app.Log.Warn("newfile: failed saving Tamil dubbed caption tag",zap.Error(err))
        }
    }

	err := _app.DB.SaveFile(file)
	if err == nil && isVideo { indexedRequestFile(file) }
	if err != nil {
		if _, ok := err.(database.FileAlreadyExistsError); ok {
			_app.Log.Debug("newfile: duplicate file skipped", zap.String("file_name", file.FileName))
			return nil
		}

		_app.Log.Warn("newfile: failed to save file", zap.Error(err))
	}

	return nil
}

// DeleteFile handles the /delete command to delete a file.
func DeleteFile(bot *gotgbot.Bot, ctx *ext.Context) error {
	m := ctx.EffectiveMessage

	if !_app.AuthAdmin(ctx) {
		return nil
	}

	var fileUniqueId string

	if f := functions.FileFromMessage(m.ReplyToMessage); f != nil {
		fileUniqueId = f.UniqueId
	} else {
		conv := conversation.NewConversatorFromUpdate(bot, ctx.Update)

		replyM, err := conv.Ask(_app.Ctx, "Please send me the file you would like to delete:", nil)
		if err != nil {
			m.Reply(bot, fmt.Sprintf("An Error occurred: %v", err), nil)
			return nil
		}

		f := functions.FileFromMessage(replyM)
		if f == nil {
			replyM.Reply(bot, "No Media Found!", nil)
			return nil
		}

		fileUniqueId = f.UniqueId
	}

	deleted, err := _app.DB.DeleteFile(fileUniqueId)
	if err != nil {
		m.Reply(bot, fmt.Sprintf("Failed to Delete File: %v", err), nil)
		_app.Log.Warn("delete file failed", zap.String("file_id", fileUniqueId), zap.Error(err))
		return nil
	}

	if deleted == 0 {
  _, err := m.Reply(bot, "No matching indexed file was found. Try /managefiles followed by the title.", nil)
  return err
 }
 _, err = m.Reply(bot, fmt.Sprintf("Deleted %d indexed record(s).", deleted), nil)
 return err
}

const (
	delAllCountDangerous = 20 // if more than this many files are to be deleted, user must be prompted for confirmation
)

// DeleteAllFiles handles the /deleteall command to delete all matching files.
func DeleteAllFiles(bot *gotgbot.Bot, ctx *ext.Context) error {
	m := ctx.EffectiveMessage

	if !_app.AuthAdmin(ctx) {
		return nil
	}

	split := strings.SplitN(m.Text, " ", 2)
	if len(split) != 2 {
		m.Reply(bot, "<b>Improper Usage, Keyword Missing!</b>\n<blockquote>Format:\n /deleteall &lt keyword&gt</blockquote>\n<blockquote>Example:\n /deleteall 720p</blockquote>", &gotgbot.SendMessageOpts{ParseMode: gotgbot.ParseModeHTML})
		return nil
	}

	keyword := split[1]
	if keyword == "" { // shouldnt happen ideally
		m.Reply(bot, "Keyword Is Empty :/", nil)
		return nil
	}

	cursor, err := _app.DB.SearchFiles(keyword)
	if err != nil {
		m.Reply(bot, fmt.Sprintf("An Error occurred: %v", err), nil)
		_app.Log.Warn("delall: search files failed", zap.Error(err), zap.String("keyword", keyword))
		return nil
	}

	defer cursor.Close(context.Background())

	f, err := autofilter.FilesFromCursor(context.Background(), cursor, DeleteAllCursorOptions{})
	if err != nil {
		m.Reply(bot, fmt.Sprintf("An Error occurred: %v", err), nil)
		_app.Log.Warn("delall: files from cursor failed", zap.Error(err), zap.String("keyword", keyword))
		return nil
	}

	if len(f) == 0 || len(f[0]) == 0 {
		m.Reply(bot, fmt.Sprintf("I Couldn't Find Anything Matching %s", keyword), nil)
		return nil
	}

	files := f[0]
	if len(files) > delAllCountDangerous {
		conv := conversation.NewConversatorFromUpdate(bot, ctx.Update)

		msg, err := conv.Ask(_app.Ctx, fmt.Sprintf("<b>⛔ Dangerous Operation</b>\n<i>Are you sure you want to delete %d files? Send <code>yes</code> to confirm or /cancel to cancel:</i>", len(files)), &gotgbot.SendMessageOpts{ParseMode: gotgbot.ParseModeHTML})
		if err != nil {
			_app.Log.Warn("delall: ask confirmation failed", zap.Error(err))
			return nil
		}

		if !strings.EqualFold(msg.Text, "yes") {
			msg.Reply(bot, "<i>Operation Cancelled !</i>", &gotgbot.SendMessageOpts{ParseMode: gotgbot.ParseModeHTML})
			return nil
		}
	}

	progM, err := m.Reply(bot, "🗑️ Deleting Files, Please Wait...", nil)
	if err != nil {
		_app.Log.Warn("delall: send progress msg failed", zap.Error(err))
		return nil
	}

	var (
		allErrors []error
		deleted   int64
	)

	for _, file := range files {
		count, err := _app.DB.DeleteFile(file.UniqueId)
 deleted += count
		if err != nil {
			allErrors = append(allErrors, err)
			continue
		}

	}

	text := fmt.Sprintf("<i><b>✅ Deleted %d Files Successfully !</b></i>", deleted)

	if len(allErrors) != 0 {
		errs := errors.Join(allErrors...)
		text += fmt.Sprintf("\nErrors occurred: %v", errs)
		_app.Log.Info("delall: errors occurs", zap.Error(errs))
	}

	_, _, err = progM.EditText(bot, text, &gotgbot.EditMessageTextOpts{ParseMode: gotgbot.ParseModeHTML})
	if err != nil {
		_app.Log.Warn("delall: update progress msg failed", zap.Error(err))
	}

	return nil
}

// DeleteAllCursorOptions implements autofilter.FilesFromCursorOptions with optimal options for the operation.
type DeleteAllCursorOptions struct{}

// ensure it implements autofilter.FilesFromCursorOptions
var _ autofilter.FilesFromCursorOptions = DeleteAllCursorOptions{}

func (DeleteAllCursorOptions) GetMaxResults() int {
	return 100 // max 100 files can be deleted in a go
}

func (DeleteAllCursorOptions) GetMaxPages() int {
	return 1 // all files are in first page
}

func (DeleteAllCursorOptions) GetMaxPerPage() int {
	return 200 // just has to be more than max results
}
