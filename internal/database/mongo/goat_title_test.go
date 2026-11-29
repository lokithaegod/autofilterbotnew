package mongo

import (
	"regexp"
	"testing"

	"go.mongodb.org/mongo-driver/bson"
)

func TestGoatTitleExcludesUploaderOnlyMatches(t *testing.T) {
	for _, tt := range []struct {
		name            string
		anyYear, in2026 bool
	}{
		{"GOAT.2026.1080p.WEB-DL.mkv", true, true},
		{"Goat (2026) 720p", true, true},
		{"[Goat] GOAT.2026.1080p.mkv", true, true},
		{"@Goat GOAT.2026.mkv", true, true},
		{"Goat Goat 2026 1080p", true, true},
		{"Goat.mkv", true, false},
		{"The Goat.2026.mkv", true, true},
		{"Goat.2016.1080p.Repack.2026.mkv", true, false},
		{"Bloodhounds.S01E01.1080p.WEB-DL.@Goat.mkv", false, false},
		{"Bloodhounds S01E02 720p WEB DL Goat", false, false},
		{"@Goat Bloodhounds.2026.S01E01.mkv", false, false},
		{"Goat Bloodhounds 2026 S01E01", false, false},
		{"Bloodhounds.2026.[Goat].mkv", false, false},
	} {
		for _, query := range []struct {
			year string
			want bool
		}{{"", tt.anyYear}, {"2026", tt.in2026}} {
			filter := movieSearchFilter("Goat", query.year)
			branches := filter.Map()["$or"].(bson.A)
			current := branches[0].(bson.D).Map()["original_file_name"].(bson.D).Map()["$regex"].(string)
			legacy := branches[1].(bson.D).Map()["file_name"].(bson.D).Map()["$regex"].(string)
			for _, pattern := range []string{current, legacy} {
				if got := regexp.MustCompile(pattern).MatchString(tt.name); got != query.want {
					t.Errorf("%q, year %q: matched %v, want %v", tt.name, query.year, got, query.want)
				}
			}
		}
	}
}
