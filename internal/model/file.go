package model

import (
	"fmt"
	"html"
	"strings"
	"unicode/utf8"

	"github.com/Jisin0/autofilterbot/internal/captiontags"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

const (
	FileTypeDocument = "document"
	FileTypeVideo    = "video"
	FileTypeAudio    = "audio"
	FileTypeVoice    = "voice"
)

// File is a single file stored in the database.
type File struct {
	Hidden bool `json:"hidden,omitempty" bson:"hidden,omitempty"`
	// Unique id of the file used to save and fetch files from db.
	UniqueId string `json:"_id" bson:"_id"`
	// Id used to send and copy files
	FileId string `json:"file_id" bson:"file_id"`
	// Name of the file including extension
	FileName string `json:"file_name" bson:"file_name"`
	// Source metadata is optional for files indexed by older versions.
	OriginalFileName string  `json:"original_file_name,omitempty" bson:"original_file_name,omitempty"`
	Caption          *string `json:"caption,omitempty" bson:"caption,omitempty"`
	// Type of file either document/video/audio.
	FileType string `json:"file_type" bson:"file_type"`
	// Size of the file in bytes.
	FileSize int64 `json:"file_size" bson:"file_size"`
	// Unix timestamp of time when file was saved.
	Time int64 `json:"time,omitempty" bson:"time,omitempty"`
	// Id of the chat/channel where the file is posted.
	ChatId int64 `json:"chat_id,omitempty" bson:"chat_id,omitempty"`
	// Link to the original message containing the file.
	MessageLink string `json:"file_link,omitempty" bson:"file_link,omitempty"`
}

type SendFileOpts struct {
	Caption   string
	SizeLabel string
	Warning   string
	Keyboard  [][]gotgbot.InlineKeyboardButton
}

const (
	malayalamSubtitleLine = "Subtitle : Malayalam Subtitles ✅"
	cineBuddyMuxCredit    = malayalamSubtitleLine + "\nMuxed By @Cine_budd_y"
	muxedSubtitleLabel    = malayalamSubtitleLine + "\nWhat is Muxed Subtitles : CLICK HERE 📝"
	muxedSubtitleCaption  = malayalamSubtitleLine + "\nWhat is Muxed Subtitles : " +
		`<a href="https://t.me/Cine_budd_y/722">CLICK HERE</a> 📝`
)

func (f *File) deliveryCaption(caption string) string { return f.formatDelivery(caption, "", "") }

func (f *File) formatDelivery(caption, size, warning string) string {
	// The dedicated mux channel is authoritative. A caption or a branded
	// filename on a regular upload is not sufficient to label it as muxed.
	if f.ChatId == PremiumChannelID && (f.FileType == FileTypeDocument || f.FileType == FileTypeVideo) {
		name := strings.TrimSpace(f.OriginalFileName)
		if name == "" {
			name = strings.TrimSpace(f.FileName)
		}
		const suffix = "\n\n(Malayalam subtitle ✅)"
		if name != "" && captiontags.IsVideoUpload(name, f.FileType == FileTypeVideo) &&
			utf8.RuneCountInString(name+suffix) <= 1024 {
			if size != "" {
				return fileDetails(name, size) + suffix + "\n" + warning
			}
			return html.EscapeString(name) + suffix
		}
	}

	if caption == "" && size != "" {
		caption = fileDetails(f.FileName, size) + "\n" + warning
	}
	if f.Caption == nil {
		return caption
	}
	source := strings.ReplaceAll(*f.Caption, "\r\n", "\n")
	if !strings.Contains(source, cineBuddyMuxCredit) && !strings.Contains(source, muxedSubtitleLabel) {
		return caption
	}

	caption = strings.ReplaceAll(caption, cineBuddyMuxCredit, muxedSubtitleCaption)
	caption = strings.ReplaceAll(caption, muxedSubtitleLabel, muxedSubtitleCaption)
	withLink := caption
	if !strings.Contains(caption, muxedSubtitleCaption) {
		withLink = muxedSubtitleCaption
		if caption != "" {
			withLink += "\n\n" + caption
		}
	}
	// Keep the complete linked caption if a long custom template would exceed Telegram's limit.
	if utf8.RuneCountInString(withLink) > 1024 {
		return muxedSubtitleCaption
	}
	return withLink
}

// Send sends the file to chatId with its delivery caption and keyboard.
func (f *File) Send(bot *gotgbot.Bot, chatId int64, opts *SendFileOpts) (*gotgbot.Message, error) {
	caption := ""
	if opts != nil {
		caption = f.formatDelivery(opts.Caption, opts.SizeLabel, opts.Warning)
	} else {
		caption = f.deliveryCaption("")
	}
	caption = withChannelInvite(caption)
	switch f.FileType {
	case FileTypeDocument:
		sendOpts := &gotgbot.SendDocumentOpts{ParseMode: gotgbot.ParseModeHTML, Caption: caption}

		if opts != nil {
			if len(opts.Keyboard) != 0 {
				sendOpts.ReplyMarkup = gotgbot.InlineKeyboardMarkup{InlineKeyboard: opts.Keyboard}
			}
		}

		return bot.SendDocument(chatId, gotgbot.InputFileByID(f.FileId), sendOpts)
	case FileTypeVideo:
		sendOpts := &gotgbot.SendVideoOpts{ParseMode: gotgbot.ParseModeHTML, Caption: caption}

		if opts != nil {
			if len(opts.Keyboard) != 0 {
				sendOpts.ReplyMarkup = gotgbot.InlineKeyboardMarkup{InlineKeyboard: opts.Keyboard}
			}
		}

		return bot.SendVideo(chatId, gotgbot.InputFileByID(f.FileId), sendOpts)
	case FileTypeAudio:
		sendOpts := &gotgbot.SendAudioOpts{ParseMode: gotgbot.ParseModeHTML, Caption: caption}

		if opts != nil {
			if len(opts.Keyboard) != 0 {
				sendOpts.ReplyMarkup = gotgbot.InlineKeyboardMarkup{InlineKeyboard: opts.Keyboard}
			}
		}

		return bot.SendAudio(chatId, gotgbot.InputFileByID(f.FileId), sendOpts)
	case FileTypeVoice:
		sendOpts := &gotgbot.SendVoiceOpts{ParseMode: gotgbot.ParseModeHTML, Caption: caption}

		if opts != nil {
			if len(opts.Keyboard) != 0 {
				sendOpts.ReplyMarkup = gotgbot.InlineKeyboardMarkup{InlineKeyboard: opts.Keyboard}
			}
		}

		return bot.SendVoice(chatId, gotgbot.InputFileByID(f.FileId), sendOpts)
	default:
		return nil, fmt.Errorf("unsupported file type %s", f.FileType)
	}
}
