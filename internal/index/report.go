package index

import (
	"fmt"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/Jisin0/autofilterbot/pkg/callbackdata"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"go.uber.org/zap"
)

func (o *Operation) finish(message *gotgbot.Message) {
	report := o.buildProgressMessage()
	var buttons [][]gotgbot.InlineKeyboardButton
	switch {
	case o.Outcomes.Errors > 0:
		report.WriteString("\n<b>Index finished with errors. Checkpoint held.</b>")
		for _, issue := range o.Outcomes.Issues[:min(5, len(o.Outcomes.Issues))] {
			fmt.Fprintf(report, "\n<a href='%s'>Post %d</a> — %s", o.postLink(issue.PostID), issue.PostID, issue.Reason)
		}
		if count := o.Outcomes.Errors - len(o.Outcomes.Issues); count > 0 {
			fmt.Fprintf(report, "\n%d more errors exceeded the report limit.", count)
		}
		ok, err := o.db.UpdateIndexOperation(o.ID, map[string]any{
			"current": o.CurrentMessageID, "saved": o.Saved, "failed": o.Failed,
			"outcomes": o.Outcomes, "report_ready": true, "is_paused": true,
		})
		if err == nil && ok {
			buttons = [][]gotgbot.InlineKeyboardButton{{{
				Text: "Retry errors", CallbackData: callbackdata.New().AddPath("index").AddArg(o.ID).AddArg(model.IndexCharRetry).ToString(),
			}}}
		} else {
			o.log.Warn("index: could not persist error report", zap.Error(err), zap.String("pid", o.ID))
			report.WriteString("\nThe report could not be saved. Retry the original range.")
		}
	case o.Failed > 0:
		report.WriteString("\n<b>Scan finished. Checkpoint held because some failures lack retry details.</b>")
		if _, err := o.db.UpdateIndexOperation(o.ID, map[string]any{"report_ready": true, "is_paused": true}); err != nil {
			o.log.Warn("index: could not store completed status", zap.Error(err))
		}
	case o.advanceCheckpointFailed():
		report.WriteString("\n<b>Files scanned, but the checkpoint could not be saved. Resume to retry the checkpoint.</b>")
		buttons = [][]gotgbot.InlineKeyboardButton{{o.ResumeButton()}}
		o.pushToDB()
	default:
		report.WriteString("\n<b>Index Operation Completed 🎉</b>")
		if err := o.db.DeleteOperation(o.ID); err != nil {
			o.log.Warn("index: could not remove completed operation", zap.Error(err))
		}
		if o.RetrySource != "" {
			_ = o.db.DeleteOperation(o.RetrySource)
		}
	}
	_, _, err := message.EditText(o.bot, report.String(), &gotgbot.EditMessageTextOpts{
		ParseMode:   gotgbot.ParseModeHTML,
		ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: buttons},
	})
	if err != nil {
		o.log.Warn("index: could not deliver index summary", zap.Error(err))
	}
	if len(o.Outcomes.Issues) > 5 {
		var details strings.Builder
		for _, issue := range o.Outcomes.Issues {
			fmt.Fprintf(&details, "%s — %s\n", o.postLink(issue.PostID), issue.Reason)
		}
		_, err := o.bot.SendDocument(o.ProgressMessageChatID, gotgbot.InputFileByReader("index-errors-"+o.ID+".txt", strings.NewReader(details.String())), nil)
		if err != nil {
			o.log.Warn("index: could not deliver detailed report", zap.Error(err))
		}
	}
}

func (o *Operation) advanceCheckpointFailed() bool {
	if err := o.db.AdvanceIndexCheckpoint(o.ChannelID, o.EndMessageID); err != nil {
		o.log.Warn("index: could not advance checkpoint", zap.Error(err))
		return true
	}
	return false
}

func (o *Operation) postLink(id int64) string {
	return fmt.Sprintf("https://t.me/c/%d/%d", TDLibChannelIDToPlain(o.ChannelID), id)
}
