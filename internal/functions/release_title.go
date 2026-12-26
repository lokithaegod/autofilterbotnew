package functions

import (
	"regexp"
	"strings"
)

// Recognize the same uploader tokens in raw Telegram names and older
// indexed names whose punctuation has been replaced by spaces.
const DramaOSTPrefix = `\[?@?dramaost(?:\]|[ ._-])[ ._-]*`

var dramaPrefix = regexp.MustCompile("(?i)^" + DramaOSTPrefix)
var reversedEpisode = regexp.MustCompile(`(?i)^((?:s[0-9]{1,2}[ ._-]*)?e[0-9]{1,3}|[0-9]{1,2}x[0-9]{1,3})[ ._-]+(.+?)[ ._-]+((?:19|20)[0-9]{2}|[0-9]{3,4}p|web|bluray|nf|x26[45]|mkv|mp4)(?:[ ._-]|$)`)
var dpTitle = regexp.MustCompile(`(?i)^d[ ._-]*p$`)

// DramaReleaseName is a view for parsing and display only. Keep the
// original filename, caption and media identifiers intact for delivery.
func DramaReleaseName(name string) string {
	name = dramaPrefix.ReplaceAllString(name, "")
	m := reversedEpisode.FindStringSubmatchIndex(name)
	if m == nil {
		return name
	}
	title := name[m[4]:m[5]]
	if dpTitle.MatchString(title) {
		title = "DP"
	}
	rest := m[6]
	if marker := name[m[6]:m[7]]; len(marker) == 4 && marker[3] >= '0' && marker[3] <= '9' {
		title += " " + marker
		rest = m[7]
	}
	return title + " " + name[m[2]:m[3]] + " " + strings.TrimLeft(name[rest:], " ._-")
}
