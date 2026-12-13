package autofilter

import (
	"testing"

	"github.com/Jisin0/autofilterbot/internal/model"
)

func TestEpisodeButtonText(t *testing.T) {
	for _, tc := range []struct {
		original, indexed, want string
	}{
		{"@Cine_budd_y.Alice.in.Borderland.S02E04.720p.mkv", "", "S02E04 · File"},
		{"@Cine_budd_y_E01_Alice_in_Borderland_2020.mkv", "", "E01 · File"},
		{"", "Alice in Borderland 2x04 720p", "S02E04 · File"},
		{"Alice.in.Borderland.2020.720p.mkv", "", "File"},
	} {
		file := File{File: model.File{OriginalFileName: tc.original, FileName: tc.indexed}}
		if got := file.episodeButtonText("File"); got != tc.want {
			t.Errorf("%q / %q: got %q, want %q", tc.original, tc.indexed, got, tc.want)
		}
	}
}
