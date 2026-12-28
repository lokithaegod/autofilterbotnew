package functions

import (
	"regexp"
	"strings"
)

var seasonQuerySuffix = regexp.MustCompile(`(?i)\s+(` + SeasonMarker + `([0-9]{1,2}))$`)

// SplitSeasonQuery separates a trailing season selector from a nonempty title.
// A full episode code stays part of the title search.
func SplitSeasonQuery(query string) (title, suffix, season string) {
	query = strings.TrimSpace(query)
	match := seasonQuerySuffix.FindStringSubmatchIndex(query)
	if match == nil || match[0] == 0 {
		return query, "", ""
	}
	title = strings.TrimSpace(query[:match[0]])
	suffix = query[match[2]:match[3]]
	season = strings.TrimLeft(query[match[4]:match[5]], "0")
	if season == "" {
		season = "0"
	}
	return title, suffix, season
}
