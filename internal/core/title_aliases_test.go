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
