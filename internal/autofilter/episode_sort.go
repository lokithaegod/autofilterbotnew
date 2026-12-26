package autofilter

import (
	"regexp"
	"sort"
	"strconv"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
)

// Recognizes common episode filenames such as Show.S01E02 and Show.1x02.
// A leading show title is used so unrelated series do not get mixed.
var seasonEpisode = regexp.MustCompile(`(?i)(?:^|[^a-z0-9])s([0-9]{1,2})[ ._-]*e([0-9]{1,3})(?:[^a-z0-9]|$)`)
var xEpisode = regexp.MustCompile(`(?i)(?:^|[^a-z0-9])([0-9]{1,2})x([0-9]{1,3})(?:[^a-z0-9]|$)`)
var episodeOnly = regexp.MustCompile(`(?i)(?:^|[^a-z0-9])e([0-9]{1,3})(?:[^a-z0-9]|$)`)

const unknownSeason = -1

var titleDivider = regexp.MustCompile(`[^a-z0-9]+`)

type episodeKey struct {
	title   string
	season  int
	episode int
	valid   bool
}

func parseEpisode(name string) episodeKey {
	lower := strings.ToLower(UnbrandedName(name))
	loc := seasonEpisode.FindStringSubmatchIndex(lower)
	if loc == nil {
		loc = xEpisode.FindStringSubmatchIndex(lower)
	}
	season := unknownSeason
	episodeGroup := 1
	if loc == nil {
		loc = episodeOnly.FindStringSubmatchIndex(lower)
		if loc == nil {
			return episodeKey{}
		}
	} else {
		season, _ = strconv.Atoi(lower[loc[2]:loc[3]])
		episodeGroup = 2
	}
	episode, err := strconv.Atoi(lower[loc[2*episodeGroup]:loc[2*episodeGroup+1]])
	if err != nil || episode == 0 {
		return episodeKey{}
	}
	title := strings.TrimSpace(titleDivider.ReplaceAllString(lower[:loc[0]], " "))
	if title == "" {
		return episodeKey{}
	}
	// Only the exact three-letter series code is a verified alias for Fringe.
	if title == "fri" {
		title = "fringe"
	}
	return episodeKey{title: title, season: season, episode: episode, valid: true}
}

// EpisodeLess sorts matching TV files by title, season and episode number.
// For non-episode files, it maintains the previous relative position.
func EpisodeLess(a, b string) bool {
	x, y := parseEpisode(a), parseEpisode(b)
	if x.valid && y.valid {
		if x.title != y.title {
			return x.title < y.title
		}
		if x.season != y.season {
			return x.season < y.season
		}
		if x.episode != y.episode {
			return x.episode < y.episode
		}
	}
	return false
}

// SortEpisodes orders a result set only when it contains a recognized episode.
// Other search result sets preserve their original order.
func SortEpisodes(pages []Files) {
	sortEpisodes(pages, false, false)
}

// SortEpisodesForQuery keeps a requested season in episode order even when
// release filenames include different title prefixes or a release year.
func SortEpisodesForQuery(pages []Files, query string) {
	_, _, season := functions.SplitSeasonQuery(query)
	sortEpisodes(pages, season != "", false)
}

// SortSearchResults orders movie files by size before paginating, and uses
// size to break ties between releases of the same episode.
func SortSearchResults(pages []Files, query string) {
	_, _, season := functions.SplitSeasonQuery(query)
	sortEpisodes(pages, season != "", true)
}

func sortEpisodes(pages []Files, singleSeason, sortMovies bool) {
	var flat []File
	var sizes []int
	episodes := 0
	for _, p := range pages {
		sizes = append(sizes, len(p))
		for _, f := range p {
			flat = append(flat, f)
			if parseEpisode(f.FileName).valid {
				episodes++
			}
		}
	}
	if episodes == 0 && !sortMovies {
		return
	}
	// Keep unrecognized filenames after episode files, preserving their order.
	sort.SliceStable(flat, func(i, j int) bool {
		a, b := parseEpisode(flat[i].FileName), parseEpisode(flat[j].FileName)
		if a.valid != b.valid {
			return a.valid
		}
		if a.valid && b.valid {
			if !singleSeason && a.title != b.title {
				return a.title < b.title
			}
			if !singleSeason && a.season != b.season {
				return a.season < b.season
			}
			if a.episode != b.episode {
				return a.episode < b.episode
			}
			return flat[i].FileSize < flat[j].FileSize
		}
		return episodes == 0 && flat[i].FileSize < flat[j].FileSize
	})
	offset := 0
	for i, n := range sizes {
		copy(pages[i], flat[offset:offset+n])
		offset += n
	}
}

// SortModelEpisodes is used by the /find and /browse catalog.
func SortModelEpisodes(files []model.File) {
	sort.SliceStable(files, func(i, j int) bool {
		a, b := parseEpisode(files[i].FileName), parseEpisode(files[j].FileName)
		if a.valid != b.valid {
			return a.valid
		}
		if a.valid && b.valid {
			return EpisodeLess(files[i].FileName, files[j].FileName)
		}
		return false
	})
}

// IsEpisode also recognizes files that omit a season, such as Signal.E03.
func IsEpisode(name string) bool {
	return parseEpisode(name).valid
}

// SeasonNumber reports the season when the filename contains an explicit season.
func SeasonNumber(name string) (int, bool) {
	key := parseEpisode(name)
	if !key.valid || key.season == unknownSeason {
		return 0, false
	}
	return key.season, true
}

// EpisodeInfo uses the same title and numbering rules as search sorting.
func EpisodeInfo(name string) (string, int, int, bool) {
	k := parseEpisode(name)
	return k.title, k.season, k.episode, k.valid && k.season != unknownSeason
}
