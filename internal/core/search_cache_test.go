package core

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
)

func searchFixture() titlePages {
	f := testDirectFile("one", "Duty.After.School.2023.S01E01.720p.mkv")
	caption := "original"
	f.Caption = &caption
	f.Audio = map[string]bool{"kor": true}
	return titlePages{title: "duty after school", regular: []autofilter.Files{{f}}, premium: []autofilter.Files{{f}}}
}

func TestCatalogIsolationAndExpiry(t *testing.T) {
	var c catalogCache
	k := catalogKey{movieSearch{"duty after school", "2023", "kor"}, 10, 1}
	ctx := context.Background()
	load := func() (titlePages, error) { return searchFixture(), nil }
	a, hit, err := c.fetch(ctx, k, load)
	if hit || err != nil {
		t.Fatal(hit, err)
	}
	a.regular[0][0].IsSelected = true
	a.premium[0][0].Audio["kor"] = false
	*a.regular[0][0].Caption = "changed"
	for i := 0; i < 2; i++ {
		b, hit, err := c.fetch(ctx, k, load)
		if !hit || err != nil || b.regular[0][0].IsSelected || !b.premium[0][0].Audio["kor"] || *b.regular[0][0].Caption != "original" {
			t.Fatal("leaked mutable search data")
		}
		b.regular[0][0].FileName = "wrong"
		b.premium[0][0].Audio["kor"] = false
	}
	for _, change := range []func(*catalogKey){
		func(v *catalogKey) { v.year = "2024" }, func(v *catalogKey) { v.audio = "tam" }, func(v *catalogKey) { v.perPage = 5 }, func(v *catalogKey) { v.revision++ },
	} {
		other := k
		change(&other)
		if _, hit, _ := c.fetch(ctx, other, load); hit {
			t.Fatal("cache crossed filter/revision")
		}
	}
	c.store(k, searchFixture(), time.Now().Add(-6*time.Minute))
	if _, hit, _ := c.fetch(ctx, k, load); hit {
		t.Fatal("expired entry")
	}
}

func TestCatalogNoPartialOrEmpty(t *testing.T) {
	for _, p := range []titlePages{{}, {regular: searchFixture().regular, premiumErr: errors.New("premium unavailable")}} {
		var c catalogCache
		for i := 0; i < 2; i++ {
			if _, hit, _ := c.fetch(context.Background(), catalogKey{}, func() (titlePages, error) { return p, nil }); hit {
				t.Fatal("cached incomplete result")
			}
		}
	}
}

func TestCatalogOneLoad(t *testing.T) {
	var c catalogCache
	var wg sync.WaitGroup
	var calls atomic.Int32
	for i := 0; i < 20; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			p, _, err := c.fetch(context.Background(), catalogKey{}, func() (titlePages, error) {
				calls.Add(1)
				time.Sleep(10 * time.Millisecond)
				return searchFixture(), nil
			})
			if err != nil || len(p.regular) != 1 {
				t.Error("missing result")
				return
			}
			p.regular[0][0].Audio["kor"] = false
		}()
	}
	wg.Wait()
	if calls.Load() != 1 {
		t.Fatal(calls.Load())
	}
}

func TestConcurrentMovieLookups(t *testing.T) {
	started := make(chan struct{})
	regular := func(string) ([]autofilter.Files, error) {
		select {
		case <-started:
			return searchFixture().regular, nil
		case <-time.After(time.Second):
			return nil, errors.New("sequential lookup")
		}
	}
	premium := func(string) ([]autofilter.Files, error) { close(started); return searchFixture().premium, nil }
	p, err := searchMovieTitles("duty after school", nil, regular, premium)
	if err != nil || len(p.regular) != 1 || len(p.premium) != 1 {
		t.Fatal(err)
	}
}

func TestBackgroundLanguage(t *testing.T) {
	c := originalLanguageCache{values: make(map[originalTitle]cachedOriginalLanguage), pending: make(map[originalTitle]bool)}
	key := originalTitle{title: "duty after school", series: true}
	done := make(chan struct{})
	var calls atomic.Int32
	resolve := func(ctx context.Context, _ originalTitle) string {
		calls.Add(1)
		select {
		case <-done:
			return "kor"
		case <-ctx.Done():
			return ""
		}
	}
	for i := 0; i < 5; i++ {
		if c.lookup(context.Background(), key, resolve) != "" {
			t.Fatal("unexpected cold result")
		}
	}
	close(done)
	until := time.Now().Add(time.Second)
	for c.lookup(context.Background(), key, resolve) != "kor" {
		if time.Now().After(until) {
			t.Fatal("language not ready")
		}
		time.Sleep(time.Millisecond)
	}
	if calls.Load() != 1 {
		t.Fatal("duplicate metadata request")
	}
}
