package core

import (
	"context"
	"errors"
	"net/http/httptest"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
)

func TestSavedAotLookupAfterTimeout(t *testing.T) {
	key := normalizeTitleAlias("Aot ")
	target := normalizeTitleAlias(" Aakasam Lo Oka Tara.")
	calls := 0
	lookup := newAliasLookup(context.Background(), func(ctx context.Context, alias string) (string, error) {
		calls++
		if calls == 1 {
			return "", context.DeadlineExceeded
		}
		if alias != key {
			t.Fatalf("wrong key %q", alias)
		}
		return target, nil
	})
	query := parseMovieSearch(autofilter.Sanitize("AOT"))
	regular := func(title string) ([]autofilter.Files, error) {
		if title != "aakasam lo oka tara" {
			t.Fatalf("searched %q instead of saved alias", title)
		}
		return []autofilter.Files{make(autofilter.Files, 7)}, nil
	}
	got, err := searchMovieTitles(query.title, lookup, regular, func(string) ([]autofilter.Files, error) { return nil, nil })
	if err != nil || got.title != target || len(got.regular) != 1 || len(got.regular[0]) != 7 || calls != 2 {
		t.Fatalf("got %q after %d reads, err %v", got.title, calls, err)
	}
}

func TestAliasReadFailureDoesNotReturnLiteralFile(t *testing.T) {
	calls := 0
	lookup := newAliasLookup(context.Background(), func(context.Context, string) (string, error) { calls++; return "", context.DeadlineExceeded })
	search := func(string) ([]autofilter.Files, error) {
		t.Fatal("unexpected fallback to literal filename")
		return nil, nil
	}
	_, err := searchMovieTitles("aot", lookup, search, search)
	if !errors.Is(err, context.DeadlineExceeded) || calls != 2 {
		t.Fatalf("reads %d error %v", calls, err)
	}
}

func TestAliasMissAndCancellation(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	calls := 0
	lookup := newAliasLookup(ctx, func(context.Context, string) (string, error) { calls++; return "", nil })
	if got, err := titleCandidates("plain", lookup); err != nil || len(got) != 1 || got[0] != "plain" || calls != 1 {
		t.Fatalf("got %v err %v reads %d", got, err, calls)
	}
	cancel()
	if _, err := lookup("aot"); !errors.Is(err, context.Canceled) || calls != 1 {
		t.Fatalf("reads %d error %v", calls, err)
	}
}

func TestHealthRevisionHeader(t *testing.T) {
	for revision, want := range map[string]string{"": "", "not-a-revision": "", "0123456789abcdef0123456789abcdef01234567": "0123456789ab"} {
		t.Setenv("RENDER_GIT_COMMIT", revision)
		w := httptest.NewRecorder()
		HealthHTTP(w, httptest.NewRequest("GET", "/healthz", nil))
		if got := w.Header().Get("X-Bot-Revision"); got != want {
			t.Fatalf("header %q want %q", got, want)
		}
	}
}
