package core

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"sync"
	"time"
	"unicode"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/captiontags"
	"github.com/Jisin0/autofilterbot/internal/functions"
)

type originalTitle struct {
	title, year string
	series      bool
}

var queryEpisodeSuffix = regexp.MustCompile(`(?i)\s+(?:s[0-9]{1,2}[ ._-]*e[0-9]{1,3}|[0-9]{1,2}x[0-9]{1,3}|e[0-9]{1,3})$`)

func normalizedMetadataTitle(title string) string {
	return strings.Join(strings.FieldsFunc(strings.ToLower(title), func(r rune) bool {
		return !unicode.IsLetter(r) && !unicode.IsNumber(r) && !unicode.IsMark(r)
	}), " ")
}

func originalTitleFromSearch(search movieSearch, pages []autofilter.Files) originalTitle {
	title, _, _ := functions.SplitSeasonQuery(search.title)
	title = queryEpisodeSuffix.ReplaceAllString(title, "")
	key := originalTitle{title: normalizedMetadataTitle(title), year: search.year, series: hasEpisodes(pages)}
	if key.year != "" || key.title == "" {
		return key
	}

	// Only take a filename year immediately after the exact searched title.
	// Unrelated series with the query in an episode title cannot vote.
	pattern := regexp.MustCompile(`^` + regexp.QuoteMeta(key.title) + ` ((?:19|20)[0-9]{2})(?: |$)`)
	for _, page := range pages {
		for _, file := range page {
			match := pattern.FindStringSubmatch(normalizedMetadataTitle(sourceFileName(file.File)))
			if len(match) == 0 {
				continue
			}
			if key.year != "" && key.year != match[1] {
				key.title = ""
				return key
			}
			key.year = match[1]
		}
	}
	return key
}

type cachedOriginalLanguage struct {
	code    string
	expires time.Time
}

var originalLanguages = struct {
	sync.Mutex
	values map[originalTitle]cachedOriginalLanguage
}{values: make(map[originalTitle]cachedOriginalLanguage)}

func originalLanguageForSearch(ctx context.Context, search movieSearch, pages []autofilter.Files) string {
	key := originalTitleFromSearch(search, pages)
	if key.title == "" {
		return ""
	}
	now := time.Now()
	originalLanguages.Lock()
	cached, hit := originalLanguages.values[key]
	originalLanguages.Unlock()
	if hit && now.Before(cached.expires) {
		return cached.code
	}
	lookup, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	var code string
	if key.series {
		code = tvOriginalLanguage(lookup, key)
	} else {
		code = filmOriginalLanguage(lookup, key)
	}
	ttl := 24 * time.Hour
	if code == "" {
		ttl = 5 * time.Minute
	}
	originalLanguages.Lock()
	if len(originalLanguages.values) >= 256 {
		clear(originalLanguages.values)
	}
	originalLanguages.values[key] = cachedOriginalLanguage{code, time.Now().Add(ttl)}
	originalLanguages.Unlock()
	return code
}

func readLanguageMetadata(ctx context.Context, endpoint string, query url.Values, out any) bool {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint+"?"+query.Encode(), nil)
	if err != nil {
		return false
	}
	req.Header.Set("User-Agent", "AutofilterMGbot/1.0 (https://github.com/lokithaegod/autofilterbotnew)")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	return resp.StatusCode == http.StatusOK && json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(out) == nil
}

type tvLanguageMatch struct {
	Show struct {
		Name      string
		Language  string
		Premiered string
	}
}

func tvOriginalLanguage(ctx context.Context, key originalTitle) string {
	var matches []tvLanguageMatch
	if !readLanguageMetadata(ctx, "https://api.tvmaze.com/search/shows", url.Values{"q": {key.title}}, &matches) {
		return ""
	}
	return selectTVLanguage(key, matches)
}

func selectTVLanguage(key originalTitle, matches []tvLanguageMatch) string {
	var code string
	for _, m := range matches {
		if normalizedMetadataTitle(m.Show.Name) != key.title ||
			(key.year != "" && !strings.HasPrefix(m.Show.Premiered, key.year+"-")) {
			continue
		}
		next := captiontags.LanguageCode(m.Show.Language)
		if next == "" || (code != "" && code != next) {
			return ""
		}
		code = next
	}
	return code
}

func filmOriginalLanguage(ctx context.Context, key originalTitle) string {
	var result struct {
		Query struct {
			Pages []struct {
				Title     string
				PageProps struct {
					Item        string `json:"wikibase_item"`
					Description string `json:"wikibase-shortdesc"`
				}
			}
		}
	}
	if !readLanguageMetadata(ctx, "https://en.wikipedia.org/w/api.php", url.Values{
		"action": {"query"}, "generator": {"search"}, "gsrsearch": {"intitle:" + key.title + " film " + key.year},
		"gsrlimit": {"10"}, "prop": {"pageprops"}, "format": {"json"}, "formatversion": {"2"},
	}, &result) {
		return ""
	}
	var entity string
	for _, page := range result.Query.Pages {
		description := strings.ToLower(page.PageProps.Description)
		title, qualifier, _ := strings.Cut(page.Title, " (")
		qualifier = strings.TrimSuffix(strings.ToLower(qualifier), ")")
		if page.PageProps.Item == "" ||
			(!strings.Contains(description, " film") && !strings.HasSuffix(qualifier, "film")) ||
			strings.Contains(description, "film series") ||
			(key.year != "" && !strings.HasPrefix(description, key.year+" ") && !strings.HasPrefix(qualifier, key.year+" ")) {
			continue
		}
		if normalizedMetadataTitle(title) != key.title {
			continue
		}
		if entity != "" && entity != page.PageProps.Item {
			return ""
		}
		entity = page.PageProps.Item
	}
	if entity == "" {
		return ""
	}
	return wikidataFilmLanguage(ctx, entity)
}

type filmLanguageClaim struct {
	Rank     string
	MainSnak struct {
		DataValue struct {
			Value struct{ ID string }
		}
	}
}

func wikidataFilmLanguage(ctx context.Context, entity string) string {
	var result struct {
		Claims map[string][]filmLanguageClaim
	}
	if !readLanguageMetadata(ctx, "https://www.wikidata.org/w/api.php", url.Values{
		"action": {"wbgetclaims"}, "entity": {entity}, "property": {"P364"}, "format": {"json"},
	}, &result) {
		return ""
	}
	return selectFilmLanguage(result.Claims["P364"])
}

func selectFilmLanguage(claims []filmLanguageClaim) string {
	ids := map[string]string{
		"Q1860": "eng", "Q9176": "kor", "Q1568": "hin", "Q1627": "tam", "Q36236": "mal",
		"Q8097": "tel", "Q33673": "kan", "Q5287": "jpn", "Q7850": "zho", "Q9192": "cmn", "Q150": "fra",
		"Q1321": "spa", "Q188": "deu", "Q652": "ita", "Q7737": "rus", "Q13955": "ara",
	}
	preferred := false
	for _, claim := range claims {
		preferred = preferred || claim.Rank == "preferred"
	}
	var code string
	for _, claim := range claims {
		if claim.Rank == "deprecated" || (preferred && claim.Rank != "preferred") {
			continue
		}
		next := ids[claim.MainSnak.DataValue.Value.ID]
		if next == "" || (code != "" && code != next) {
			return ""
		}
		code = next
	}
	return code
}
