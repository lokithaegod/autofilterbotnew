package functions

import "regexp"

// A bare greeting must never trigger an external lookup. A release year
// disambiguates a small set of titles that are also common greetings.
var greetingTitle = regexp.MustCompile(`(?i)^(hello|hi|hey)$`)
var greetingYear = regexp.MustCompile(`^(19|20)[0-9]{2}$`)

func YearQualifiedGreeting(title, year string) bool {
	return greetingTitle.MatchString(title) && greetingYear.MatchString(year)
}
