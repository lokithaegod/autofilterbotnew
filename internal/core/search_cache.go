package core

import (
	"context"
	"maps"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
)

// Store only catalog data. Access, premium expiry, selection, links and the
// callback session are generated separately for every request.
type catalogKey struct {
	movieSearch
	perPage  int
	revision uint64
}
type catalogEntry struct {
	pages   titlePages
	expires time.Time
	files   int
}
type catalogCache struct {
	sync.Mutex
	entries map[catalogKey]catalogEntry
	loading map[catalogKey]chan struct{}
	count   int
}

var searchCatalogCache catalogCache

func cloneCatalog(src []autofilter.Files) []autofilter.Files {
	if src == nil {
		return nil
	}
	out := make([]autofilter.Files, len(src))
	for i, page := range src {
		out[i] = make(autofilter.Files, len(page))
		for j, f := range page {
			f.Audio = maps.Clone(f.Audio)
			if f.Caption != nil {
				caption := *f.Caption
				f.Caption = &caption
			}
			f.IsSelected = false
			out[i][j] = f
		}
	}
	return out
}
func (p titlePages) copy() titlePages {
	p.regular = cloneCatalog(p.regular)
	p.premium = cloneCatalog(p.premium)
	return p
}

func (c *catalogCache) fetch(ctx context.Context, key catalogKey, load func() (titlePages, error)) (titlePages, bool, error) {
	for {
		c.Lock()
		if e, ok := c.entries[key]; ok && time.Now().Before(e.expires) {
			c.Unlock()
			return e.pages.copy(), true, nil
		}
		if done := c.loading[key]; done != nil {
			c.Unlock()
			select {
			case <-done:
				continue
			case <-ctx.Done():
				return titlePages{}, false, ctx.Err()
			}
		}
		if c.loading == nil {
			c.loading = make(map[catalogKey]chan struct{})
		}
		done := make(chan struct{})
		c.loading[key] = done
		c.Unlock()
		defer func() { c.Lock(); delete(c.loading, key); close(done); c.Unlock() }()
		pages, err := load()
		if err == nil && pages.premiumErr == nil && ctx.Err() == nil {
			c.store(key, pages, time.Now())
		}
		return pages, false, err
	}
}

func (c *catalogCache) store(key catalogKey, p titlePages, now time.Time) {
	n := 0
	for _, section := range [][]autofilter.Files{p.regular, p.premium} {
		for _, page := range section {
			n += len(page)
		}
	}
	if n == 0 || n > 1000 {
		return
	}
	entry := catalogEntry{p.copy(), now.Add(5 * time.Minute), n}
	c.Lock()
	defer c.Unlock()
	if c.entries == nil {
		c.entries = make(map[catalogKey]catalogEntry)
	}
	for k, e := range c.entries {
		if k.revision < key.revision || k == key || !now.Before(e.expires) {
			delete(c.entries, k)
			c.count -= e.files
		}
	}
	for len(c.entries) >= 128 || c.count+n > 4000 {
		var oldest catalogKey
		var first time.Time
		for k, e := range c.entries {
			if first.IsZero() || e.expires.Before(first) {
				first = e.expires
				oldest = k
			}
		}
		c.count -= c.entries[oldest].files
		delete(c.entries, oldest)
	}
	c.entries[key] = entry
	c.count += n
}
