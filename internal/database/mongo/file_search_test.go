package mongo

import (
 "regexp"
 "testing"
)

func TestFilenameSearchPattern(t *testing.T) {
 query:="once upon a time in hollywood"
 names:=[]string{
  "Once.Upon.A.TimeIn.Hollywood.2019.720p.BluRay.x264-[YTS.LT].mp4",
  "Once.Upon.A.TimeIn.Hollywood.2019.1080p.BluRay.x264-[YTS.LT].mp4",
  "Once_Upon_a_Time_in_Hollywood_2019_720p_BluRay_H264_AAC_RARBG.mp4",
  "Once.Upon.a.Time.in.Hollywood.2019.1080p.BluRay.x265-RARBG.mp4",
 }
 pattern:=regexp.MustCompile(filenameSearchPattern(query))
 for _,name:=range names {
  if !pattern.MatchString(name) {t.Errorf("failed to match %q",name)}
 }
 if pattern.MatchString("Completely.Different.Movie.2019.mp4") {t.Fatal("matched unrelated file")}
}
func TestFilenameSearchEscapesRegex(t *testing.T) {
 pattern:=regexp.MustCompile(filenameSearchPattern("show (2024)"))
 if !pattern.MatchString("Show.(2024).mkv"){t.Fatal("expected literal parentheses match")}
 if regexp.MustCompile(filenameSearchPattern("")).MatchString("anything"){t.Fatal("empty query matched")}
}

func TestThe100FilenameWithEpisode(t *testing.T) {
	name := "the.100.s01e02.720p.bluray.x265.mkv"
	for _, tc := range []struct {
		query string
		want bool
	}{
		{"the 100", true},
		{"the 100 s01e02", true},
		{"the 100 s01e03", false},
		{"the 1000", false},
	} {
		if got := regexp.MustCompile(filenameSearchPattern(tc.query)).MatchString(name); got != tc.want {
			t.Errorf("%q matched %q = %v, want %v", tc.query, name, got, tc.want)
		}
	}
}

func TestSeasonQueryMatchesIndexedEpisodeFormats(t *testing.T) {
	for _, query := range []string{"The 100 S03", "The 100 S3", "The 100 Season 3"} {
		pattern := regexp.MustCompile(filenameSearchPattern(query))
		for _, tc := range []struct {
			name string
			want bool
		}{
			{"The.100.S03E03.720p.mkv", true},
			{"The.100.S3.E04.1080p.mkv", true},
			{"The.100.2014.S03E05.mkv", true},
			{"The.100.3x06.mkv", true},
			{"The.100.Season.3.Complete.zip", true},
			{"The.100.S02E03.mkv", false},
			{"The.100.S30E03.mkv", false},
			{"The.1000.S03E03.mkv", false},
			{"Different.Series.S03E03.mkv", false},
		} {
			if got := pattern.MatchString(tc.name); got != tc.want {
				t.Errorf("%q matched %q = %v, want %v", query, tc.name, got, tc.want)
			}
		}
	}
}

func TestFringeSeasonQueryKeepsAbbreviatedFiles(t *testing.T) {
	abbreviated := aliasRegex(t, "Fringe Season 3")
	pattern := regexp.MustCompile(abbreviated)
	if !pattern.MatchString("fri.s03e03.mkv") || pattern.MatchString("fri.s02e03.mkv") {
		t.Fatal("season filter did not preserve the Fringe episode alias")
	}
}
