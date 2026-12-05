package model

import (
	"fmt"
	"strings"
	"unicode/utf8"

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
	Caption  string
	Keyboard [][]gotgbot.InlineKeyboardButton
}

const cineBuddySubtitleCredit = "Subtitle : Malayalam Subtitles ✅\nMuxed By @Cine_budd_y"

func (f *File) deliveryCaption(caption string) string {
	if f.Caption == nil || !strings.Contains(strings.ReplaceAll(*f.Caption, "\r\n", "\n"), cineBuddySubtitleCredit) ||
		strings.Contains(caption, cineBuddySubtitleCredit) {
		return caption
	}
	if caption == "" {
		return cineBuddySubtitleCredit
	}
	withCredit := cineBuddySubtitleCredit + "\n\n" + caption
	// Telegram rejects oversized captions. Keep the full credit if a custom
	// delivery template leaves insufficient room.
	if utf8.RuneCountInString(withCredit) > 1024 {
		return cineBuddySubtitleCredit
	}
	return withCredit
}

// Send sends the file to chatId with its delivery caption and keyboard.
func (f *File) Send(bot *gotgbot.Bot, chatId int64, opts *SendFileOpts) (*gotgbot.Message, error) {
	caption := ""
	if opts != nil {
		caption = opts.Caption
	}
	caption = f.deliveryCaption(caption)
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
