package mongo

import (
	"context"
	"regexp"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

func (c *Client) SaveFile(f *model.File) error {
	defer c.catalogRevision.Add(1)
	if f.ChatId == model.PremiumChannelID {
		return c.savePremiumFile(f)
	}
	// Find any with matching file_id
	byID := fileIdFilter(f.FileId)
	if err := c.fileCollection.FindOne(c.ctx, byID).Err(); err != mongo.ErrNoDocuments {
		if err == nil {
			if f.MessageLink != "" {
				filter := append(byID, bson.E{Key: "file_link", Value: bson.M{"$in": bson.A{nil, ""}}})
				if _, err := c.fileCollection.UpdateMany(c.ctx, filter, bson.M{"$set": bson.M{"file_link": f.MessageLink, "chat_id": f.ChatId}}); err != nil {
					return err
				}
			}
			return c.saveDuplicateCaption(f, byID)
		}
		return err
	}

	// Find a document that starts with the same file_name and is within a 100 byte range of file_size
	duplicateFilter := bson.D{
		{Key: "file_name", Value: bson.D{{Key: "$regex", Value: "^" + regexp.QuoteMeta(f.FileName) + "$"}}},
		{Key: "file_size", Value: bson.D{
			{Key: "$gte", Value: f.FileSize - 100},
			{Key: "$lte", Value: f.FileSize + 100},
		}},
	}
	if err := c.fileCollection.FindOne(c.ctx, duplicateFilter).Err(); err != mongo.ErrNoDocuments {
		if err == nil {
			// The approximate duplicate check remains in place. Copy metadata
			// only when the byte size is also an exact match.
			exact := bson.D{{Key: "file_name", Value: f.FileName}, {Key: "file_size", Value: f.FileSize}}
			return c.saveDuplicateCaption(f, exact)
		}
		return err
	}

	_, err := c.fileCollection.InsertOne(c.ctx, f)

	return err
}

func (c *Client) saveDuplicateCaption(f *model.File, identity bson.D) error {
	if f.Caption != nil {
		filter := append(identity, bson.E{Key: "caption", Value: bson.M{"$exists": false}})
		if _, err := c.fileCollection.UpdateMany(c.ctx, filter, captionUpdate(f.OriginalFileName, *f.Caption)); err != nil {
			return err
		}
	}
	return database.FileAlreadyExistsError{FileName: f.FileName}
}

func captionUpdate(filename, caption string) bson.M {
	fields := bson.M{"caption": caption}
	if filename != "" {
		fields["original_file_name"] = filename
	}
	return bson.M{"$set": fields}
}

// SetFileCaptionForMedia refreshes source metadata on existing rows only.
func (c *Client) SetFileCaptionForMedia(id, filename string, size int64, caption string) (int, error) {
	defer c.catalogRevision.Add(1)
	identities := bson.A{bson.M{"_id": id}}
	if filename != "" && size > 0 {
		identities = append(identities, bson.M{
			"file_name": bson.M{"$in": []string{filename, functions.RemoveSymbols(functions.RemoveExtension(filename))}},
			"file_size": size,
		})
	}
	ctx, cancel := context.WithTimeout(c.ctx, 12*time.Second)
	defer cancel()
	result, err := c.fileCollection.UpdateMany(ctx, bson.M{"$or": identities}, captionUpdate(filename, caption))
	return int(result.MatchedCount), err
}

func (c *Client) SaveFiles(files ...*model.File) []error {
	var errs []error

	for _, f := range files {
		if err := c.SaveFile(f); err != nil {
			errs = append(errs, err)
		}
	}

	return errs
}

func (c *Client) GetFile(fileId string) (*model.File, error) {
	res := c.fileCollection.FindOne(c.ctx, bson.D{{Key: "$and", Value: bson.A{idFilter(fileId), visibleFiles()}}})
	if err := res.Err(); err != nil {
		return nil, err
	}

	var f model.File

	err := res.Decode(&f)

	return &f, err
}

func (c *Client) DeleteFile(fileId string) (int64, error) {
	defer c.catalogRevision.Add(1)
	result, err := c.fileCollection.DeleteMany(c.ctx, idFilter(fileId))
	return result.DeletedCount, err
}

const episodePrefix = `(?i)^[ ._-]*(?:@?cine[ ._-]*budd[ ._-]*y[ ._-]+|@[a-z0-9_]+[ .-]+|\[[^\]]+\][ ._-]+)*(?:` + functions.DramaOSTPrefix + `)?`

var exactEpisodeQuery = regexp.MustCompile(`(?i)^(.+?)[ ._-]+` + functions.CapturedSeasonEpisode + `$`)

func episodePattern(season, episode string) string {
	return "(?:" + functions.SeasonMarker + season + functions.EpisodeMarker + episode + "|" + season + "x" + episode + ")"
}

// Capture offsets differ for S01E02 and 1x02. Only digit captures enter the regex.
func exactTag(parts []string) string {
	if parts[0] == "" {
		parts = parts[2:]
	}
	digits := func(s string, width int) string {
		n := strings.TrimLeft(s, "0")
		if n == "" {
			n = "0"
		}
		return strings.Repeat("0?", width-len(n)) + n
	}
	return episodePattern(digits(parts[0], 2), digits(parts[1], 3))
}

// filenameSearchPattern makes natural text searches match separator-heavy filenames.
// It tolerates joined words (TimeIn), dots, spaces, hyphens, and underscores.
// Tokens are escaped to keep search input as text rather than regex syntax.
func filenameSearchPattern(query string) string {
	title, _, season := functions.SplitSeasonQuery(query)
	pattern := filenameTitlePattern(title)
	normal := pattern + "($|[^a-z0-9])"
	var tag string
	if season != "" {
		normal = pattern + seasonFilenameSuffix(season)
		n := season
		if len(n) == 1 {
			n = "0?" + n
		}
		tag = episodePattern(n, functions.EpisodeDigits)
	} else if m := exactEpisodeQuery.FindStringSubmatch(title); m != nil {
		pattern = filenameTitlePattern(m[1])
		tag = exactTag(m[2:])
		normal = pattern + `[^a-z0-9]+(?:(?:19|20)[0-9]{2}[^a-z0-9]+)?` + tag + `(?:[^a-z0-9]|$)`
	} else {
		return normal
	}
	// Support episode-first releases without matching another show's episode title.
	return normal + "|" + episodePrefix + tag + "[ ._-]+" + strings.TrimPrefix(pattern, "(?i)(^|[^a-z0-9])") + "(?:[^a-z0-9]|$)"
}

func filenameTitlePattern(query string) string {
	words := strings.Fields(strings.ToLower(query))
	if len(words) == 0 {
		return "(?i)^$"
	}
	if len(words) > 20 {
		words = words[:20]
	}
	for i, w := range words {
		words[i] = regexp.QuoteMeta(w)
		if i == 0 && w == "dp" {
			words[i] = "d[ ._-]*p"
		}
	}
	return "(?i)(^|[^a-z0-9])" + strings.Join(words, "[^a-z0-9]*")
}

func seasonFilenameSuffix(season string) string {
	// A release year can sit between the title and the episode or season.
	// Ending on a token boundary keeps season 3 separate from season 30.
	number := regexp.QuoteMeta(season)
	if len(season) == 1 {
		number = "0?" + number
	}
	return `[^a-z0-9]+(?:(?:19|20)[0-9]{2}[^a-z0-9]+)?(?:` + functions.SeasonMarker + number + `(?:` + functions.EpisodeMarker + functions.EpisodeDigits + `)?|` + number + `x[0-9]{1,3})(?:[^a-z0-9]|$)`
}

// Fringe episodes have both "fri.s01e01..." and "Fringe.S04E13..."
// names. The alias is intentionally limited to the short episode prefix.
var fringeAlias = regexp.MustCompile(`(?i)^(?:fringe|fri)(?:[ ._-]+` + functions.CapturedSeasonEpisode + `)?$`)

// Goat is both a movie title and an uploader name. Require it in the
// title position, including for older rows whose sanitization removed the @ marker.
func goatFileSearchFilter(year string) bson.D {
	const title = `(?i)^[^a-z0-9@\[]*(?:(?:\[[^\]]+\]|@[a-z0-9_]+)[ ._-]+)*(?:goat[ ._-]+)?(?:the[ ._-]+)?goat`
	const release = `(?:$|\.(?:mkv|mp4|avi|mov|webm|m4v|ts|wmv|srt|ass|ssa|vtt|sub|zip)$|[ ._()\[\]-]+(?:(?:19|20)[0-9]{2}|(?:360|480|720|1080|2160)p|4k|s[0-9]{1,2}e[0-9]{1,3}|web[ ._-]*dl|webrip|bluray|brrip|hdrip)(?:[^a-z0-9]|$))`
	pattern := title + release
	if year != "" {
		pattern = title + `[ ._()\[\]-]+` + regexp.QuoteMeta(year) + `(?:[^a-z0-9]|$)`
	}
	return originalTitleFilter(pattern)
}

func originalTitleFilter(pattern string) bson.D {
	match := bson.D{{Key: "$regex", Value: pattern}}
	return bson.D{{Key: "$or", Value: bson.A{
		bson.D{{Key: "original_file_name", Value: match}},
		bson.D{{Key: "original_file_name", Value: bson.D{{Key: "$in", Value: bson.A{nil, ""}}}}, {Key: "file_name", Value: match}},
	}}}
}

func fileSearchFilter(query string) bson.D {
	if strings.EqualFold(strings.TrimSpace(query), "old") {
		// Match the release title at the start of the filename, after any uploader tags.
		const pattern = `(?i)^[^a-z0-9@\[]*(?:(?:\[[^\]]+\]|@[a-z0-9_]+)[ ._-]+)*old[ ._()\[\]-]+2021(?:[^a-z0-9]|$)`
		match := bson.D{{Key: "$regex", Value: pattern}}
		return bson.D{{Key: "$or", Value: bson.A{
			bson.D{{Key: "original_file_name", Value: match}},
			bson.D{{Key: "original_file_name", Value: bson.D{{Key: "$in", Value: bson.A{nil, ""}}}}, {Key: "file_name", Value: match}},
		}}}
	}
	title, suffix, season := functions.SplitSeasonQuery(query)
	const fringeShortPrefix = `(?i)^[ ._-]*(?:(?:@?cine[ ._-]+budd[ ._-]+y[ ._-]+|@[a-z0-9_]+[ .-]+|\[[^\]]+\][ ._-]+))*fri`
	if season != "" && (strings.EqualFold(title, "fringe") || strings.EqualFold(title, "fri")) {
		return bson.D{{Key: "$or", Value: bson.A{
			bson.D{{Key: "file_name", Value: bson.D{{Key: "$regex", Value: filenameSearchPattern("fringe " + suffix)}}}},
			bson.D{{Key: "file_name", Value: bson.D{{Key: "$regex", Value: fringeShortPrefix + seasonFilenameSuffix(season)}}}},
		}}}
	}
	query = strings.TrimSpace(query)
	parts := fringeAlias.FindStringSubmatch(query)
	if parts == nil {
		return bson.D{{Key: "file_name", Value: bson.D{{Key: "$regex", Value: filenameSearchPattern(query)}}}}
	}
	canonical := "fringe"
	alias := fringeShortPrefix + `[._ -]+` + functions.SeasonEpisodeTag + `(?:[^a-z0-9]|$)`
	if parts[1] != "" || parts[3] != "" {
		canonical += " s" + parts[1] + parts[3] + "e" + parts[2] + parts[4]
		alias = fringeShortPrefix + `[._ -]+` + exactTag(parts[1:]) + `(?:[^a-z0-9]|$)`
	}
	original := bson.D{{Key: "file_name", Value: bson.D{{Key: "$regex", Value: filenameSearchPattern(canonical)}}}}
	return bson.D{{Key: "$or", Value: bson.A{
		original,
		bson.D{{Key: "file_name", Value: bson.D{{Key: "$regex", Value: alias}}}},
	}}}
}

func (c *Client) SearchFiles(query string) (database.Cursor, error) {
	return c.fileCollection.Find(context.Background(), bson.M{"$and": bson.A{fileSearchFilter(query), visibleFiles()}},
		options.Find().SetSort(bson.M{"time": -1}).SetLimit(500))
}

// SearchMovieCandidates keeps the title pattern and release year independent
// so sequel subtitles may appear between them.
func (c *Client) SearchMovieCandidates(ctx context.Context, query, year string, filterAudio bool) (database.Cursor, error) {
	filter := candidateMovieFilter(query, year)
	if constraint := episodeTitleConstraint(query); constraint != nil {
		filter = bson.D{{Key: "$and", Value: bson.A{filter, constraint}}}
	}
	opts := options.Find().SetSort(bson.M{"time": -1})
	if !filterAudio {
		opts.SetLimit(500)
	}
	return c.fileCollection.Find(ctx, bson.D{{Key: "$and", Value: bson.A{filter, visibleFiles(), excludeSRT()}}}, opts)
}

// episodeTitleConstraint excludes matches found only in an episode name or
// release tag after the episode number. Keep files that also match the show
// title before that number or immediately after a leading episode tag.
func episodeTitleConstraint(query string) bson.D {
	title, _, _ := functions.SplitSeasonQuery(query)
	if m := exactEpisodeQuery.FindStringSubmatch(title); m != nil {
		title = m[1]
	}
	if title == "" {
		return nil
	}
	if strings.EqualFold(title, "dramaost") {
		return bson.D{{Key: "file_name", Value: bson.M{"$not": bson.M{"$regex": episodePrefix + functions.EpisodeTag + "[ ._-]+"}}}}
	}
	pattern := filenameTitlePattern(title)
	episodeTag := functions.EpisodeTag
	episode := `(?:^|[^a-z0-9])` + episodeTag
	afterEpisode := "(?i)" + episode + "(?:[^a-z0-9].*)?" + pattern + "(?:[^a-z0-9]|$)"
	beforeEpisode := pattern + "(?:[^a-z0-9].*)?" + episode + "(?:[^a-z0-9]|$)"
	// A leading episode number can follow uploader or release-group tags.
	leadingEpisode := episodePrefix + episodeTag +
		`[ ._-]+` + strings.TrimPrefix(pattern, `(?i)(^|[^a-z0-9])`) + `(?:[^a-z0-9]|$)`
	return bson.D{{Key: "$or", Value: bson.A{
		bson.M{"file_name": bson.M{"$not": bson.M{"$regex": afterEpisode}}},
		bson.M{"file_name": bson.M{"$regex": beforeEpisode}},
		bson.M{"file_name": bson.M{"$regex": leadingEpisode}},
	}}}
}

func candidateMovieFilter(query, year string) bson.D {
	dated := movieSearchFilter(query, year)
	if year == "" || strings.TrimSpace(query) == "" {
		return dated
	}
	// Only allow an undated release at an exact title boundary. Exclude
	// explicit dates elsewhere in the release suffix, including remakes.
	const prefix = `(?i)^[^a-z0-9@\[]*(?:(?:\[[^\]]+\]|@[a-z0-9_]+)[ ._-]+)*`
	const sep = `[^a-z0-9]+`
	parts := strings.Fields(query)
	for i := range parts {
		parts[i] = regexp.QuoteMeta(parts[i])
	}
	const suffix = `(?:$|\.(?:mkv|mp4|avi|mov|webm|m4v|ts|wmv)$|[^a-z0-9]+(?:\d{3,4}p|4k|hdtvrip|hdtv|web|webdl|webrip|bluray|brrip|hdrip|dvdrip|remastered|unrated|extended|nf|amzn|multi|dual|malayalam|hindi|tamil|telugu|kannada|korean|english|japanese|mal|eng|hin|tam|kor|tel|kan|jpn|x26[45]|hevc)(?:[^a-z0-9]|$))`
	undated := originalTitleFilter(prefix + strings.Join(parts, sep) + `(?!.*[^a-z0-9](?:19|20)\d\d(?:[^a-z0-9]|$))` + suffix)
	return bson.D{{Key: "$or", Value: bson.A{dated, undated}}}
}
func movieSearchFilter(query, year string) bson.D {
	// Keep "Say Hello for Me (2007)" from satisfying "Hello 2007".
	if functions.YearQualifiedGreeting(query, year) {
		const prefix = `(?i)^[^a-z0-9@\[]*(?:(?:\[[^\]]+\]|@[a-z0-9_]+)[ ._-]+)*`
		return originalTitleFilter(prefix + regexp.QuoteMeta(query) + `[^a-z0-9]+` + regexp.QuoteMeta(year) + `(?:[^a-z0-9]|$)`)
	}
	if strings.EqualFold(strings.TrimSpace(query), "goat") {
		return goatFileSearchFilter(year)
	}
	title := fileSearchFilter(query)
	if year == "" {
		return title
	}
	return bson.D{{Key: "$and", Value: bson.A{title, bson.D{
		{Key: "file_name", Value: bson.D{{Key: "$regex", Value: filenameSearchPattern(year)}}},
	}}}}
}

// fileIdFilter creates a bson filter to match by file_id.
func fileIdFilter(id string) bson.D {
	return bson.D{{Key: "file_id", Value: id}}
}

// Filter before the candidate limit, leaving admin file management untouched.
func excludeSRT() bson.M {
	pattern := bson.M{"$not": bson.M{"$regex": `(?i)(?:^|[ ._-])srt\s*$`}}
	return bson.M{"file_name": pattern, "original_file_name": pattern}
}
