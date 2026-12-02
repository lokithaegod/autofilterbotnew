package core

import (
	"errors"
	"slices"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
)

func TestAlternateTitles(t *testing.T) {
	for _, tt := range []struct {
		query string
		want  []string
	}{
		{"THE HUNDRED", []string{"the 100"}},
		{"The Hundred S03", []string{"the 100 s03"}},
		{"The Hundred Season 3", []string{"the 100 season 3"}},
		{"12 Monkeys Season 3", []string{"twelve monkeys season 3"}},
		{"The Hundred S01E02", []string{"the 100 s01e02"}},
		{"The 100 S01E02", []string{"the hundred s01e02"}},
		{"The One Hundred S02E04", []string{"the 100 s02e04"}},
		{"One Day", []string{"1 day"}},
		{"12 Monkeys", []string{"twelve monkeys"}},
		{"Hunger Games", nil},
		{"1917", nil},
		{"S01E02", nil},
	} {
		if got := alternateTitles(tt.query); !slices.Equal(got, tt.want) {
			t.Errorf("alternateTitles(%q) = %v, want %v", tt.query, got, tt.want)
		}
	}
}

func TestTitleFallbackOrder(t *testing.T) {
	searchErr := errors.New("database unavailable")
	for _, tt := range []struct {
		name, hit string
		err       error
		want      []string
	}{
		{"exact title takes priority", "one day", nil, []string{"one day"}},
		{"fallback uses a separate search", "1 day", nil, []string{"one day", "1 day"}},
		{"errors do not trigger another search", "", searchErr, []string{"one day"}},
		{"no match checks both", "", nil, []string{"one day", "1 day"}},
	} {
		t.Run(tt.name, func(t *testing.T) {
			var calls []string
			got, err := searchTitleVariants("one day", func(title string) (autofilter.Files, error) {
				calls = append(calls, title)
				if title == tt.hit {
					return autofilter.Files{{}}, nil
				}
				return nil, tt.err
			})
			if !slices.Equal(calls, tt.want) || !errors.Is(err, tt.err) || (len(got) > 0) != (tt.hit != "") {
				t.Fatalf("calls %v, results %v, error %v", calls, got, err)
			}
		})
	}
}

func TestAliasPreservesRequestedFilters(t *testing.T) {
	catalog, err := parseDiscover("The Hundred S01E02 year:2014 lang:tam quality:720p")
	if err != nil || catalog.Year != "2014" || catalog.Language != "tam" || catalog.Quality != "720p" {
		t.Fatalf("filtered catalog query %+v, %v", catalog, err)
	}
	if got := alternateTitles(catalog.Query); !slices.Equal(got, []string{"the 100 s01e02"}) {
		t.Fatalf("episode alias = %v", got)
	}
	alert := availabilityQuery(42, "The Hundred S01E02 2014 Tamil")
	if alert.Year != "2014" || alert.Audio != "tam" || !slices.Equal(alternateTitles(alert.Title), []string{"the 100 s01e02"}) {
		t.Fatalf("alert query %+v", alert)
	}
}

func TestSeasonResultOrderingAcrossIndexedFilenameVariants(t *testing.T) {
	pages := []autofilter.Files{
		{mockFile("The.100.2014.S03E03.720p.mkv"), mockFile("The.100.S03E02.720p.mkv")},
		{mockFile("The.100.3x01.mkv")},
	}
	autofilter.SortEpisodesForQuery(pages, "The Hundred Season 3")
	got := []string{pages[0][0].FileName, pages[0][1].FileName, pages[1][0].FileName}
	want := []string{"The.100.3x01.mkv", "The.100.S03E02.720p.mkv", "The.100.2014.S03E03.720p.mkv"}
	if !slices.Equal(got, want) {
		t.Fatalf("episodes = %v, want %v", got, want)
	}
}

func TestAdminTitleAliasesPreserveSearchSelectors(t *testing.T) {
	query := parseMovieSearch("crown files s03e04 2025 tamil")
	var titles []string
	results, err := searchTitleVariants(query.title, func(title string) ([]string, error) {
		titles = append(titles, title)
		if title == "the crown s03e04" && query.year == "2025" && query.audio == "tam" {
			return []string{"release"}, nil
		}
		return nil, nil
	}, func(alias string) string {
		if alias == "crown files" {
			return "the crown"
		}
		return ""
	})
	if err != nil || len(results) != 1 || len(titles) != 2 || titles[0] != query.title {
		t.Fatalf("alias fallback searched %v and returned %v, %v", titles, results, err)
	}
	if got := resolveTitleAlias("Crown Files Season 3", func(string) string { return "the crown" }); got != "the crown season 3" {
		t.Fatalf("season suffix lost: %q", got)
	}
}

func TestDirectTitleMatchSkipsAdminAliasLookup(t *testing.T) {
	got, err := searchTitleVariants("crown files", func(string) ([]string, error) {
		return []string{"direct"}, nil
	}, func(string) string {
		t.Fatal("direct results should take precedence over admin aliases")
		return ""
	})
	if err != nil || len(got) != 1 {
		t.Fatalf("unexpected direct results: %v, %v", got, err)
	}
}
