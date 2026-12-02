package index

import (
	"errors"
	"slices"
	"strings"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/database"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/amarnathcjd/gogram/telegram"
	"go.uber.org/zap"
)

type reportFixtureDB struct{ database.Database }

func (reportFixtureDB) SaveFile(file *model.File) error {
	switch file.FileName {
	case "already.mkv":
		return database.FileAlreadyExistsError{FileName: file.FileName}
	case "failure.zip":
		return errors.New("fixture storage error")
	}
	return nil
}

func TestIndexOutcomesAndExactRetryPosts(t *testing.T) {
	op := &Operation{
		Index: &model.Index{StartMessageID: 10, EndMessageID: 16, CurrentMessageID: 9, ChannelID: -1003931602584},
		db:    reportFixtureDB{}, log: zap.NewNop(),
	}
	doc := func(id int32, name string) telegram.Message {
		return &telegram.MessageObj{ID: id, Media: &telegram.MessageMediaDocument{
			Document: &telegram.DocumentObj{ID: int64(id), Attributes: []telegram.DocumentAttribute{
				&telegram.DocumentAttributeFilename{FileName: name},
			}},
		}}
	}
	op.processBatch(op.inputMessageSlice(), []telegram.Message{
		doc(16, "failure.zip"), doc(12, "already.mkv"), doc(10, "saved.mkv"),
		&telegram.MessageObj{ID: 13},
		&telegram.MessageObj{ID: 14, Media: &telegram.MessageMediaPhoto{}},
		doc(15, ""),
	})
	got := op.Outcomes
	if op.Saved != 1 || got.Duplicate != 1 || got.Empty != 2 || got.Unsupported != 2 || got.Errors != 1 {
		t.Fatalf("unexpected outcomes: saved=%d %+v", op.Saved, got)
	}
	if len(got.Issues) != 1 || got.Issues[0].PostID != 16 || !strings.Contains(got.Issues[0].Reason, "save") {
		t.Fatalf("expected exact failed post: %+v", got.Issues)
	}
	if link := op.postLink(16); link != "https://t.me/c/3931602584/16" {
		t.Fatalf("unexpected post link: %s", link)
	}
	op.RetryPosts = []int64{12, 16}
	op.CurrentMessageID = 12
	var retried []int32
	for _, input := range op.inputMessageSlice() {
		retried = append(retried, input.(*telegram.InputMessageID).ID)
	}
	if !slices.Equal(retried, []int32{16}) {
		t.Fatalf("retry included unrelated posts: %v", retried)
	}
}
