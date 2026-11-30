package core

import (
	"slices"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/model"
)

func TestManagedSourceLinks(t *testing.T) {
	for _, tc := range []struct{ input, path string }{
		{"https://t.me/c/3931602584/4289?single", "c/3931602584/4289"},
		{"t.me/s/Storage_Channel/42", "Storage_Channel/42"},
		{"https://other.example/t.me/c/123/2", ""},
		{"https://t.me@other.example/channel/42", ""},
		{"https://t.me/channel/0", ""},
	} {
		path, ok := parseManagedSourceLink(tc.input)
		if ok != (tc.path != "") || (ok && path != tc.path) {
			t.Errorf("%q returned (%q, %v), want %q", tc.input, path, ok, tc.path)
		}
	}
}

func TestManageButtonsKeepExactFileIdentity(t *testing.T) {
	rows := managedFileButtons(model.File{UniqueId: "indexed-video", Hidden: true}, 1)
	if len(rows) != 2 || rows[0].CallbackData != "managefile|undo|indexed-video" ||
		rows[1].CallbackData != "managefile|delete|indexed-video" {
		t.Fatalf("unexpected actions for a hidden indexed file: %v", rows)
	}
}

func TestMovieSectionSizeOrderAcrossPages(t *testing.T) {
	video := func(id, quality string, size int64) autofilter.File {
		return autofilter.File{File: model.File{UniqueId: id, FileName: "Hoppers.2026." + quality + ".WEB-DL.mkv", FileSize: size}}
	}
	groups := groupDirectMovieFiles([]autofilter.Files{
		{video("849", "720p", 849880000), video("952", "720p", 952460000), video("1780", "1080p", 1780000000)},
		{video("2110", "1080p", 2110000000), video("670", "720p", 670020000), video("1550", "1080p", 1550000000), video("3720", "2160p", 3720000000)},
	}, nil)
	var ids []string
	for _, file := range groups.english() {
		ids = append(ids, file.UniqueId)
	}
	want := []string{"670", "849", "952", "1550", "1780", "2110", "3720"}
	if !slices.Equal(ids, want) {
		t.Fatalf("got %v, want %v", ids, want)
	}
}
