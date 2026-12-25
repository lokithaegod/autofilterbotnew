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
			}, nil)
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
	}, func(alias string) (string, error) {
		if alias == "crown files" {
			return "the crown", nil
		}
		return "", nil
	})
	if err != nil || len(results) != 1 || len(titles) != 1 || titles[0] != "the crown s03e04" {
		t.Fatalf("alias searched %v and returned %v, %v", titles, results, err)
	}
	if got, err := resolveTitleAlias("Crown Files Season 3", func(string) (string, error) { return "the crown", nil }); err != nil || got != "the crown season 3" {
		t.Fatalf("season suffix lost: %q", got)
	}
}

func TestAdminAliasPriority(t *testing.T) {
	const target = "aakasam lo oka tara"
	for _, tc := range []struct {
		name             string
		regular, premium int
		want             string
	}{
		{"both names match", 7, 0, target},
		{"only premium alias matches", 0, 2, target},
		{"both sections match", 4, 3, target},
		{"alias empty", 0, 0, "aot"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var calls []string
			lookup := func(key string) (string, error) {
				if key != "aot" {
					t.Fatalf("unexpected alias %q", key)
				}
				return target, nil
			}
			regular := func(title string) ([]autofilter.Files, error) {
				calls = append(calls, title)
				count := tc.regular
				if title == "aot" {
					count = 1
				}
				if count == 0 {
					return nil, nil
				}
				return []autofilter.Files{make(autofilter.Files, count)}, nil
			}
			premium := func(title string) ([]autofilter.Files, error) {
				if title != target || tc.premium == 0 {
					return nil, nil
				}
				return []autofilter.Files{make(autofilter.Files, tc.premium)}, nil
			}
			got, err := searchMovieTitles("aot", lookup, regular, premium)
			wantCalls := []string{target}
			wantCount := tc.regular
			if tc.want == "aot" {
				wantCalls = append(wantCalls, "aot")
				wantCount = 1
			}
			if err != nil || got.title != tc.want || !slices.Equal(calls, wantCalls) ||
				len(slices.Concat(got.regular...)) != wantCount || len(slices.Concat(got.premium...)) != tc.premium {
				t.Fatalf("got %q, calls %v, error %v", got.title, calls, err)
			}
		})
	}
}

func TestAdminAliasChangesAndFallback(t *testing.T) {
	target := "first title"
	lookup := func(string) (string, error) { return target, nil }
	search := func(title string) ([]string, error) {
		if title == "missing" {
			return nil, nil
		}
		return []string{title}, nil
	}
	for _, tc := range []struct{ saved, want string }{
		{"first title", "first title"}, {"replacement", "replacement"}, {"missing", "aot"}, {"", "aot"},
	} {
		target = tc.saved
		got, err := searchTitleVariants("aot", search, lookup)
		if err != nil || !slices.Equal(got, []string{tc.want}) {
			t.Fatalf("alias %q: %v %v", target, got, err)
		}
	}
	if got, err := titleCandidates("one day", func(string) (string, error) { return "1 day", nil }); err != nil || !slices.Equal(got, []string{"1 day", "one day"}) {
		t.Fatalf("repeated number variant: %v", got)
	}
}
