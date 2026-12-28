package core

import (
	"fmt"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"html"
)

// Single downloads and batch sends use the same caption and deletion time.
func deliveryOptions(ctx *ext.Context, f *model.File, minutes int, keyboard inlineRows) *model.SendFileOpts {
	opts := &model.SendFileOpts{SizeLabel: functions.FileSizeToString(f.FileSize), Keyboard: keyboard}
	if minutes > 0 {
		unit := "minutes"
		if minutes == 1 {
			unit = "minute"
		}
		opts.Warning = fmt.Sprintf("<blockquote>⚠️ <i>This file will be automatically deleted in <b>%d %s</b>. Forward it to another chat or Saved Messages.</i></blockquote>", minutes, unit)
	}
	// Respect a customized template, including its placement of the warning.
	const previousDefault = "<i>{file_name}</i>\n\n<b>📂 File Size</b>: <code>{file_size}</code>\n{warn}"
	if template := _app.Config.FileCaption; template != "" && template != previousDefault {
		opts.Caption = _app.FormatText(ctx, template, map[string]any{"file_name": html.EscapeString(f.FileName), "file_size": opts.SizeLabel, "warn": opts.Warning})
	}
	return opts
}
