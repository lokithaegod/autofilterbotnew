package functions

// Capture-free fragments shared by filename parsing, labels and MongoDB queries.
// Separators can be spaces after indexing, even if the upload used dots.
const (
	SeasonMarker     = `s(?:eason)?[ ._-]*`
	EpisodeMarker    = `[ ._-]*e(?:pisode)?[ ._-]*`
	SeasonDigits     = `[0-9]{1,2}`
	EpisodeDigits    = `[0-9]{1,3}`
	SeasonEpisodeTag = `(?:` + SeasonMarker + SeasonDigits + EpisodeMarker + EpisodeDigits + `|` + SeasonDigits + `x` + EpisodeDigits + `)`
	EpisodeTag       = `(?:` + SeasonEpisodeTag + `|e` + EpisodeDigits + `)`
	// The two alternatives capture (season, episode) in groups 1-2 or 3-4.
	CapturedSeasonEpisode = `(?:` + SeasonMarker + `(` + SeasonDigits + `)` + EpisodeMarker + `(` + EpisodeDigits + `)|(` + SeasonDigits + `)x(` + EpisodeDigits + `))`
)
