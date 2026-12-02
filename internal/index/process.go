package index

import (
	"errors"
	"fmt"

	"github.com/Jisin0/autofilterbot/internal/database"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/Jisin0/autofilterbot/pkg/fileid"
	"github.com/amarnathcjd/gogram/telegram"
	"go.uber.org/zap"
)

func (o *Operation) processBatch(requested []telegram.InputMessage, messages []telegram.Message) {
	byID := make(map[int64]*telegram.MessageObj, len(messages))
	for _, message := range messages {
		if post, ok := message.(*telegram.MessageObj); ok {
			byID[int64(post.ID)] = post
		}
	}
	for _, request := range requested {
		postID := int64(request.(*telegram.InputMessageID).ID)
		msg := byID[postID]
		if msg == nil {
			o.Outcomes.Empty++
			continue
		}

		if msg.Media == nil {
			o.log.Debug("index: msg has no media", zap.String("pid", o.ID), zap.Int32("msg_id", msg.ID))
			o.Outcomes.Empty++
			continue
		}

		media, ok := msg.Media.(*telegram.MessageMediaDocument)
		if !ok {
			o.log.Debug("index: unsupported media type", zap.String("pid", o.ID), zap.Int32("msg_id", msg.ID), zap.String("type", fmt.Sprintf("%T", msg.Media)))
			o.Outcomes.Unsupported++
			continue
		}

		doc, ok := media.Document.(*telegram.DocumentObj)
		if !ok {
			o.log.Debug("index: document is empty", zap.String("pid", o.ID), zap.Int32("msg_id", msg.ID), zap.String("type", fmt.Sprintf("%T", media.Document)))
			o.Outcomes.Empty++
			continue
		}

		var (
			fileType            = model.FileTypeDocument
			fileIDType          = fileid.Document
			fileName            string
			unsupportedDocument bool
		)

		for _, attr := range doc.Attributes {
			switch a := attr.(type) {
			case *telegram.DocumentAttributeAnimated, *telegram.DocumentAttributeHasStickers, *telegram.DocumentAttributeImageSize, *telegram.DocumentAttributeSticker:
				o.log.Debug("unsupported document type", zap.String("pid", o.ID), zap.Int32("msg_id", msg.ID), zap.Any("attr", a))
				unsupportedDocument = true
			case *telegram.DocumentAttributeAudio:
				if a.Voice {
					fileType = model.FileTypeVoice
					fileIDType = fileid.Voice
				} else {
					fileType = model.FileTypeAudio
					fileIDType = fileid.Audio
				}
			case *telegram.DocumentAttributeVideo:
				fileType = model.FileTypeVideo
				fileIDType = fileid.Video
			case *telegram.DocumentAttributeFilename:
				fileName = a.FileName
			}
		}

		if unsupportedDocument {
			o.Outcomes.Unsupported++
			continue
		}

		if fileName == "" {
			o.log.Debug("filename attribute not found", zap.String("pid", o.ID), zap.Int32("msg_id", msg.ID))
			o.Outcomes.Unsupported++
			continue
		}

		f := fileid.FileID{
			Type:          fileIDType,
			DC:            int(doc.DcID),
			ID:            doc.ID,
			AccessHash:    doc.AccessHash,
			FileReference: doc.FileReference,
		}

		fileID, err := fileid.EncodeFileID(f)
		if err != nil {
			o.log.Warn("encode file id failed", zap.String("pid", o.ID), zap.Int32("msg_id", msg.ID), zap.Error(err))
			o.recordIndexError(postID, "Could not encode Telegram file ID")
			continue
		}

		file := model.File{
			UniqueId:         functions.RandString(15),
			FileId:           fileID,
			FileName:         fileName,
			OriginalFileName: fileName,
			Caption:          &msg.Message,
			FileType:         fileType,
			FileSize:         int64(doc.Size),
			Time:             int64(msg.Date),
			ChatId:           o.ChannelID,
			MessageLink:      fmt.Sprintf("https://t.me/c/%d/%d", functions.ChatIdToMtproto(o.ChannelID), msg.ID),
		}

		if err := o.db.SaveFile(&file); err != nil {
			var duplicate database.FileAlreadyExistsError
			if errors.As(err, &duplicate) {
				o.Outcomes.Duplicate++
			} else {
				o.log.Warn("index: save file failed", zap.Error(err), zap.String("pid", o.ID), zap.Int64("msg_id", postID))
				o.recordIndexError(postID, "Could not save file to the index")
			}
			continue
		}

		o.Saved++
	}
}

const maxIndexIssueDetails = 10000

func (o *Operation) recordIndexError(postID int64, reason string) {
	o.Outcomes.Errors++
	if len(o.Outcomes.Issues) < maxIndexIssueDetails {
		o.Outcomes.Issues = append(o.Outcomes.Issues, model.IndexIssue{PostID: postID, Reason: reason})
	}
}
