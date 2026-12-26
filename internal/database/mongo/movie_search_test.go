package mongo

import (
	"regexp"
	"testing"

	"go.mongodb.org/mongo-driver/bson"
)

func TestMovieSearchTitleAndYearAreIndependent(t *testing.T) {
	filter := movieSearchFilter("Hunger Games", "2023")
	parts := filter.Map()["$and"].(bson.A)
	pattern := func(part interface{}) *regexp.Regexp {
		return regexp.MustCompile(part.(bson.D).Map()["file_name"].(bson.D).Map()["$regex"].(string))
	}
	title, year := pattern(parts[0]), pattern(parts[1])
	for _, tc := range []struct {
		name string
		want bool
	}{
		{"The.Hunger.Games.The.Ballad.of.Songbirds.and.Snakes.2023.720p.mkv", true},
		{"The Hunger Games 2023 Tamil Dubbed", true},
		{"HungerGames_(2023)_Tamil.mkv", true},
		{"The.Hunger.Games.2012.Tamil.mkv", false},
		{"Hunger.Games.20230.mkv", false},
		{"Another.Movie.2023.Tamil.mkv", false},
	} {
		if got := title.MatchString(tc.name) && year.MatchString(tc.name); got != tc.want {
			t.Errorf("%q matched = %v, want %v", tc.name, got, tc.want)
		}
	}
	if _, exists := movieSearchFilter("Hunger Games", "").Map()["$and"]; exists {
		t.Fatal("title-only search should have no year constraint")
	}
}

func TestEpisodeTitleConstraint(t *testing.T) {
	filter := episodeTitleConstraint("Signal")
	parts := filter.Map()["$or"].(bson.A)
	not := parts[0].(bson.M)["file_name"].(bson.M)["$not"].(bson.M)
	after := regexp.MustCompile(not["$regex"].(string))
	before := regexp.MustCompile(parts[1].(bson.M)["file_name"].(bson.M)["$regex"].(string))
	leading := regexp.MustCompile(parts[2].(bson.M)["file_name"].(bson.M)["$regex"].(string))
	title := regexp.MustCompile(filenameSearchPattern("Signal"))
	for name, want := range map[string]bool{
		"Signal.2016.S01E01.720p.mkv":           true,
		"Signal.E02.HDTVRip.mkv":                true,
		"Signal.S01E03.The.Signal.mkv":          true,
		"Ted.Lasso.S02E06.The.Signal.1080p.mkv": false,
		"Ted.Lasso.2x06.The.Signal.mkv":         false,
		"Ted.Lasso.E06.Signal.mkv":              false,
		"Signal.2024.1080p.mkv":                 true,
	} {
		if got := title.MatchString(name) && (!after.MatchString(name) || before.MatchString(name) || leading.MatchString(name)); got != want {
			t.Errorf("Signal matches %q = %v, want %v", name, got, want)
		}
	}
}

func TestLeadingEpisodeBeforeShowTitle(t *testing.T) {
	parts := episodeTitleConstraint("Alice in Borderland").Map()["$or"].(bson.A)
	pattern := regexp.MustCompile(parts[2].(bson.M)["file_name"].(bson.M)["$regex"].(string))
	for name, want := range map[string]bool{
		"@Cine_budd_y_E01_Alice_in_Borderland_2020_720p.mkv": true,
		"@Cine_budd_y.E02.Alice.in.Borderland.2020.720p.mkv": true,
		"E03.Alice.in.Borderland.2020.mkv":                   true,
		"Cine budd y E03 Alice in Borderland 2020 720p":      true,
		"Another.Series.E03.Alice.in.Borderland.mkv":         false,
	} {
		if got := pattern.MatchString(name); got != want {
			t.Errorf("leading episode matches %q = %v, want %v", name, got, want)
		}
	}
}

func TestEpisodeFirstSeriesQueries(t *testing.T) {
	for _, name := range []string{"@Cine_budd_y.DramaOST.S01E06.D.P.2021.720p.mkv", "Cine_budd_y DramaOST S01E06 D P 2021 720p", "DramaOST.S01E06.DP.2021"} {
		for query, want := range map[string]bool{"dp": true, "dp 2021": true, "dp season 1": true, "dp s01e06": true, "dp s01e05": false, "dp s02": false, "dp 2022": false} {
			if got := regexp.MustCompile(filenameSearchPattern(query)).MatchString(name); got != want {
				t.Errorf("%s for %q = %v", query, name, got)
			}
		}
	}
	for _, name := range []string{"Another.Show.S01E06.D.P.2021.mkv", "DramaOST.S01E06.DPX.2021.mkv", "DramaOST.S10E06.DP.2021.mkv"} {
		if regexp.MustCompile(filenameSearchPattern("dp s1")).MatchString(name) {
			t.Error(name)
		}
	}
}
