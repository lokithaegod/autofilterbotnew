package core

import (
	"context"
	"fmt"
	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/captiontags"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/amarnathcjd/gogram/telegram"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

const tvProvider = "ProSearchY11Bot"

var sizeLabel = regexp.MustCompile(`(?i)^\[([0-9]+(?:\.[0-9]+)?) (MB|GB)\]\s*(.+)$`)
var nextLabel = regexp.MustCompile(`(?i)^\s*(?:next(?:\s*(?:\[|\()?\s*([0-9]+)\s*/\s*([0-9]+)\s*(?:\]|\))?)?\s*(?:➡️?|»|>>|→|⏩)?|➡️?|»|>>|→|⏩)\s*$`)
var episodeLabel = regexp.MustCompile(`(?i)^\[?S(\d{1,2})E(\d{1,3})\]?\s*(.+)$`)
var standaloneEpisode = regexp.MustCompile(`(?i)^(.+?)[ ._|-]+(?:ep|episode)[ ._-]*(\d{1,3})\b`)
var releaseTail = regexp.MustCompile(`\s+((?:19|20)\d\d)$`)
var splitWords = regexp.MustCompile("[^a-z0-9]+")

func words(s string) string {
	return strings.TrimSpace(splitWords.ReplaceAllString(strings.ToLower(s), " "))
}

type importPlan struct {
	title, year, audio      string
	season, episode         int
	movies, series, matched bool
	sizes                   movieSizes
	seen                    map[string]bool
	posted                  int
}

func newImportPlan(title, year, audio string) *importPlan {
	p := &importPlan{title: title, year: year, audio: audio, seen: map[string]bool{}}
	if t, s, e, ok := autofilter.EpisodeInfo(title); ok {
		p.title, p.season, p.episode, p.series = t, s, e, true
	} else if t, _, s := functions.SplitSeasonQuery(title); s != "" {
		p.title = t
		p.season, _ = strconv.Atoi(s)
		p.series = true
	} else if m := standaloneEpisode.FindStringSubmatch(title); m != nil {
		p.title = m[1]
		p.episode, _ = strconv.Atoi(m[2])
		p.series = true
	}
	return p
}
func (p *importPlan) providers() []string {
	if p.series {
		return []string{tvProvider}
	}
	if p.movies {
		return []string{proSearchBot}
	}
	return []string{proSearchBot, tvProvider}
}
func (p *importPlan) tvKey(name string) (string, int) {
	t, s, e, ok := autofilter.EpisodeInfo(name)
	if !ok {
		m := standaloneEpisode.FindStringSubmatch(name)
		if m == nil {
			return "", 0
		}
		t = words(m[1])
		s = 0
		e, _ = strconv.Atoi(m[2])
	}
	if t != p.title {
		m := releaseTail.FindStringSubmatch(t)
		if m == nil || p.year != "" && m[1] != p.year {
			return "", 0
		}
		t = releaseTail.ReplaceAllString(t, "")
	} else if p.year != "" {
		return "", 0
	}
	if t != p.title || e <= 0 || p.season != 0 && p.season != s || p.episode != 0 && p.episode != e {
		return "", 0
	}
	return fmt.Sprintf("s%de%d", s, e), s*10000 + e
}
func (p *importPlan) inventory(ctx context.Context) error {
	cur, e := _app.DB.SearchMovieCandidates(ctx, p.title, "", true)
	if e != nil {
		return e
	}
	defer cur.Close(ctx)
	pages, e := collectSearchFiles(ctx, cur, 2001, 100, "", _app.DB.FindTamilDubCaptionTags, true)
	if e != nil {
		return e
	}
	n := 0
	for _, page := range pages {
		for _, f := range page {
			n++
			if n > 2000 {
				return noProviderMatch
			}
			name := sourceFileName(f.File)
			// Compare movie sizes across audio tags, but keep requested TV audio separate.
			if p.audio != "" && !f.Audio[p.audio] && autofilter.IsEpisode(name) {
				continue
			}
			p.index(name, f.FileSize)
		}
	}
	return ctx.Err()
}

// Use hundredths of a MiB even above 1 GiB. Rounded GB labels are too coarse.
func movieSizeKey(size int64) string {
	if size < 1<<20 {
		return strconv.FormatInt(size, 10) + "B"
	}
	return fmt.Sprintf("%.2fMB", float64(size)/(1<<20))
}

var movieVariant = regexp.MustCompile(`^(?:unrated|extended|remastered|directors|bluray|web|webrip|brrip|hdrip|hdtvrip|hdtv|dvdrip|webdl|amzn|nf|4k|hdr10|dvd|xvid)$`)

func (p *importPlan) movieSizeIdentity(name string, size int64) string {
	t := words(autofilter.ButtonTitle(name))
	suffix, ok := strings.CutPrefix(t, p.title+" ")
	if t == p.title {
		suffix = ""
	} else if !ok {
		return ""
	}
	year := ""
	for i, part := range strings.Fields(suffix) {
		if movieYearToken.MatchString(part) {
			year = part
			break
		}
		// Do not treat a sequel or another title with a shared prefix as the same movie.
		if i == 0 && !storeDetail.MatchString(part) && captiontags.LanguageCode(part) == "" && !movieVariant.MatchString(part) {
			return ""
		}
	}
	if year != "" && p.year != "" && year != p.year {
		return ""
	}
	return year + "|" + movieSizeKey(size)
}

func (p *importPlan) index(name string, size int64) {
	if k, _ := p.tvKey(name); k != "" {
		p.series = true
		p.seen[k] = true
		return
	}
	if autofilter.IsEpisode(name) {
		return
	}
	if key := p.movieSizeIdentity(name, size); key != "" && size > 0 {
		p.rememberMovie(key, size)
		p.seen[key] = true
		if matchesImport(name, p.title, p.year, "") {
			p.movies = true
		}
	}
}

type choice struct {
	data []byte
	rank int
	key  string
}

func (p *importPlan) buttons(kb *telegram.ReplyInlineMarkup, tv bool, page int) ([]choice, []byte) {
	var picks []choice
	var next []byte
	if kb == nil {
		return nil, nil
	}
	for _, row := range kb.Rows {
		if row == nil {
			continue
		}
		for _, raw := range row.Buttons {
			b, ok := raw.(*telegram.KeyboardButtonCallback)
			if !ok || b == nil || b.RequiresPassword || len(b.Data) == 0 || len(b.Data) > 64 {
				continue
			}
			if x := nextLabel.FindStringSubmatch(b.Text); x != nil {
				total, _ := strconv.Atoi(x[2])
				if (!tv && (x[1] == "" || page < total)) || (tv && x[1] == strconv.Itoa(page) && page < total) {
					next = b.Data
				}
				continue
			}
			m := sizeLabel.FindStringSubmatch(b.Text)
			if m == nil {
				continue
			}
			label := m[3]
			if tv {
				if x := episodeLabel.FindStringSubmatch(label); x != nil {
					rest := words(x[3])
					prefix := p.title
					if rest != prefix && !strings.HasPrefix(rest, prefix+" ") {
						continue
					}
					after := strings.Fields(strings.TrimPrefix(rest, prefix))
					if len(after) > 0 {
						if !movieYearToken.MatchString(after[0]) {
							continue
						}
						prefix += " " + after[0]
					}
					label = prefix + " S" + x[1] + "E" + x[2]
				}
				key, r := p.tvKey(label)
				if key != "" && !p.seen[key] {
					picks = append(picks, choice{b.Data, r, key})
				}
			} else if matchesImport(label+".mkv", p.title, p.year, "") {
				picks = append(picks, choice{data: b.Data, rank: movieResolution(label)})
			}
		}
	}
	sort.SliceStable(picks, func(i, j int) bool { return picks[i].rank > picks[j].rank })
	return picks, next
}
func pauseImport(ctx context.Context, d time.Duration) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(d):
		return nil
	}
}
func (p *importPlan) fileKey(name string, size int64, tv bool) string {
	if size <= 0 || !captiontags.IsVideoUpload(name, false) {
		return ""
	}
	if tv {
		if p.audio != "" && !detectedAudio(model.File{FileName: name}, false)[p.audio] {
			return ""
		}
		k, _ := p.tvKey(name)
		return k
	}
	if !matchesImport(name, p.title, p.year, p.audio) {
		return ""
	}
	key := p.movieSizeIdentity(name, size)
	if key != "" && p.seen["|"+movieSizeKey(size)] {
		return "|" + movieSizeKey(size)
	}
	return key
}

// Only use file and NEXT callbacks in a direct reply from the resolved bot.
// Never follow URLs, redirects, password prompts or join requests.
func (p *importPlan) search(ctx context.Context, c *telegram.Client, target *telegram.InputPeerChannel, provider, query string) error {
	tv := provider == tvProvider
	setImportSource(provider)
	source, err := scanCall(ctx, func() (any, error) { return c.ResolveUsername(provider) })
	if err != nil {
		return err
	}
	bot, ok := source.(*telegram.UserObj)
	if !ok || !bot.Bot || !strings.EqualFold(bot.Username, provider) || tv && bot.ID != 7821017513 {
		return noProviderMatch
	}
	peer := &telegram.InputPeerUser{UserID: bot.ID, AccessHash: bot.AccessHash}

	if query == "" || ctx.Err() != nil {
		return noProviderMatch
	}
	sent, err := scanCall(ctx, func() (*telegram.NewMessage, error) {
		return c.SendMessage(peer, query, &telegram.SendOptions{Silent: true})
	})
	if err != nil {
		return err
	}
	if sent == nil || sent.ID <= 0 {
		return noProviderMatch
	}
	var pages moviePages
	var menu int32
	high := sent.ID
	tap := func(data []byte) error {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		_, e := scanCall(ctx, func() (*telegram.MessagesBotCallbackAnswer, error) {
			return c.MessagesGetBotCallbackAnswer(&telegram.MessagesGetBotCallbackAnswerParams{Peer: peer, MsgID: menu, Data: data})
		})
		return e
	}
	attempts := 0
	used := map[string]bool{}
	page := 1
	var waiting string
	waitUntil := -1
	pollLimit, attemptLimit := 30, 10

	var movies []*telegram.NewMessage
	collected := map[int64]bool{}
	finish := func() error {
		if !tv {
			_app.Log.Info(fmt.Sprintf("movie scan pages=%d candidates=%d", pages.count, len(movies)))
		}
		sort.SliceStable(movies, func(i, j int) bool {
			a, b := movies[i].File, movies[j].File
			return betterMovie(a.Name, a.Size, b.Name, b.Size)
		})
		for _, m := range movies {
			k := p.fileKey(m.File.Name, m.File.Size, false)
			if k != "" {
				if e := p.postCandidate(ctx, c, target, m, k, false); e != nil {
					return e
				}
			}
		}
		return nil
	}
	for poll := 0; !tv || poll < pollLimit; poll++ {
		if err = pauseImport(ctx, 3*time.Second); err != nil {
			return err
		}
		messages, e := scanCall(ctx, func() ([]telegram.NewMessage, error) {
			return c.GetHistory(peer, &telegram.HistoryOption{Limit: 25, MinID: sent.ID})
		})
		if e != nil {
			return e
		}
		// An edited menu can fall outside the recent history window.
		if pages.pending && len(messages) >= 25 {
			old, fetchErr := scanCall(ctx, func() ([]telegram.NewMessage, error) {
				return c.GetMessages(peer, &telegram.SearchOption{IDs: []int32{menu}})
			})
			if fetchErr != nil {
				return fetchErr
			}
			messages = append(messages, old...)
		}
		var picks []choice
		var next []byte
		for _, m := range messages {
			if m.ID > sent.ID && m.Message != nil && m.Message.Out {
				return noProviderMatch
			}
		}
		for i := range messages {
			m := &messages[i]
			if m.Message == nil || m.ID <= sent.ID {
				continue
			}
			if m.SenderID() != bot.ID {
				continue
			}
			if m.IsReply() && m.ReplyToMsgID() != sent.ID && m.ReplyToMsgID() != menu {
				continue
			}
			// Protected notices may still require owner action. Never copy their contents.
			if m.File == nil && joinRequired(m.Message.Message) {
				_app.Log.Warn("provider requires channel membership")
				notifyImportJoin(ctx, provider)
				return finish()
			}
			if m.Message.Noforwards {
				continue
			}
			if kb, ok := m.Message.ReplyMarkup.(*telegram.ReplyInlineMarkup); ok && m.IsReply() && m.ReplyToMsgID() == sent.ID && kb != nil {
				if tv && (menu == 0 || menu == m.ID) {
					menu = m.ID
					picks, next = p.buttons(kb, true, page)
				} else if !tv && m.ID >= menu && pages.accept(p, kb) {
					menu = m.ID
					waitUntil = -1
				}
			}
			if m.ID <= high || m.File == nil || m.Document() == nil || m.Document().ID == 0 || m.Document().Size != m.File.Size {
				continue
			}
			k := p.fileKey(m.File.Name, m.File.Size, tv)
			if k == "" || waiting != "" && waiting != k {
				continue
			}
			waiting = ""
			if !pages.pending {
				waitUntil = -1
			}
			p.matched = true
			if !tv {
				if !collected[m.Document().ID] {
					collected[m.Document().ID] = true
					movies = append(movies, m)
				}
				continue
			}
			if e = p.postCandidate(ctx, c, target, m, k, true); e != nil {
				return e
			}
			if p.posted == 3 {
				return finish()
			}
		}
		for _, m := range messages {
			if m.ID > high {
				high = m.ID
			}
		}
		if menu == 0 {
			if poll >= 3 || tv && p.matched {
				return finish()
			}
			continue
		}
		// Give the last callback time to deliver before selecting another file.
		if poll < waitUntil {
			continue
		}
		if !tv {
			if pages.pending {
				_app.Log.Warn("movie scan stalled on repeated or missing menu")
				if e := finish(); e != nil {
					return e
				}
				return noProviderMatch
			}
			data := pages.action()
			if data == nil {
				return finish()
			}
			waitUntil = poll + 4
			if e = tap(data); e != nil {
				return e
			}
			continue
		}
		if attempts >= attemptLimit {
			return finish()
		}
		var selected []byte
		for _, pick := range picks {
			if !used[string(pick.data)] && !p.seen[pick.key] {
				selected = pick.data
				waiting = pick.key
				waitUntil = poll + 4
				break
			}
		}
		if selected == nil {
			if page >= 3 || next == nil || used[string(next)] {
				return finish()
			}
			selected = next
			page++
			waitUntil = poll + 2
			waiting = ""
		}
		used[string(selected)] = true
		attempts++
		if e = tap(selected); e != nil {
			return e
		}
	}
	return finish()
}

func (p *importPlan) postCandidate(ctx context.Context, c *telegram.Client, target *telegram.InputPeerChannel, m *telegram.NewMessage, k string, tv bool) error {
	var e error
	if p.seen[k] || (!tv && p.closeMovie(k, m.File.Size)) {
		importDuplicate(k)
		return nil
	}
	if p.posted > 0 {
		if e = pauseImport(ctx, 10*time.Second); e != nil {
			return e
		}
	}
	// The catalog can change while waiting for the provider.
	if e = p.inventory(ctx); e != nil {
		return e
	}
	if p.seen[k] || (!tv && p.closeMovie(k, m.File.Size)) {
		importDuplicate(k)
		return nil
	}
	reserved, attempted := false, false
	result, e := scanCall(ctx, func() (*telegram.NewMessage, error) {
		var reserveErr error
		reserved, reserveErr = _app.DB.ReserveImport(ctx, m.Document().ID)
		if reserveErr != nil || !reserved {
			return nil, reserveErr
		}
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		attempted = true
		return c.SendMedia(target, m.Document(), storeMediaOptions(m.File.Name, m.Message.Message))
	})
	if e != nil {
		if _, refused := accountFloodDelay(e); reserved && (!attempted || refused) {
			save, done := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
			if _app.DB.ReleaseRefusedImport(save, m.Document().ID) != nil {
				_app.Log.Warn("unable to release refused import hold")
			}
			done()
		}
		return e
	}
	p.seen[k] = true
	if !reserved {
		importDuplicate(k)
		return nil
	}
	if result == nil || result.ID <= 0 {
		return noProviderMatch
	}
	if !tv {
		p.rememberMovie(k, m.File.Size)
	}
	p.posted++
	recordPostedFile(m.File.Name, m.File.Size, result.ID, tv)
	if !tv && p.title == "hello" && p.year == "2007" {
		_app.Log.Info(fmt.Sprintf("Hello 2007 posted id=%d resolution=%d size=%s", result.ID, movieResolution(m.File.Name), movieSizeKey(m.File.Size)))
	}
	_app.Log.Info("group import forwarded to movie store")
	if e = _app.DB.ConfirmImport(ctx, m.Document().ID); e != nil {
		return e
	}
	return nil
}

// Copy Telegram's existing document reference, replacing only the caption.
// Never reuse source entities, which can carry hidden links.
var storeNameLink = regexp.MustCompile(`(?i)(?:https?://|tg://|www\.|(?:t|telegram)\.me/|telegram\.dog/)\S+|@[a-z0-9_]+`)
var storeLink = regexp.MustCompile(`(?i)(?:https?://|tg://|www\.|(?:t|telegram)\.me/|telegram\.dog/)\S+|@[a-z0-9_]+|\b[a-z0-9-]+\.(?:com|org|net|xyz|site|online|link|club|cc|me|in|io|to|app|info|pro|co)\b(?:/\S*)?`)
var storePromo = regexp.MustCompile(`(?i)\b(?:join|follow|subscribe|updates?|channels?|telegram|prosearch\w*|latest uploads?|download|click|share|forward|deleted?|support us|watch now|premium access)\b`)
var storeDetail = regexp.MustCompile(`(?i)\b(?:audio|subtitles?|subs?|esub|msub|duration|bitrate|size|resolution|quality|language|codec|video|hevc|av1|x26[45]|h\.?26[45]|aac|e?ac3|ddp?|dts|\d{3,4}p|\d{1,2}\s*bit|\d+\s*(?:kbps|mbps|mb|gb)|hindi|tamil|english|korean|malayalam|telugu|kannada|japanese|dual|multi|web[- ]?dl|webrip|bluray|hdr|4k)\b|\d+:\d\d|[🎧🔊💬]`)

func storeMediaOptions(name, caption string) *telegram.MediaOptions {
	clean := func(line string) string {
		return strings.Trim(strings.Join(strings.Fields(storeLink.ReplaceAllString(line, " ")), " "), " .|-")
	}
	// Dotted movie titles can contain words like "in" and "to" that resemble domains.
	title := strings.Trim(strings.Join(strings.Fields(storeNameLink.ReplaceAllString(name, " ")), " "), " .|-")
	if title == "" {
		title = "Video"
	}
	lines := []string{title}
	for _, raw := range strings.Split(caption, "\n") {
		line := clean(raw)
		if line == "" || storePromo.MatchString(line) || !storeDetail.MatchString(line) || strings.Contains(line, "@") || storeLink.MatchString(line) {
			continue
		}
		low := strings.ToLower(line)
		if strings.Contains(low, strings.ToLower(title)) || strings.HasSuffix(low, ".mkv") || strings.HasSuffix(low, ".mp4") {
			continue
		}
		lines = append(lines, line)
	}
	text := strings.Join(lines, "\n")
	// Limit in UTF-16 units without splitting emoji.
	units := 0
	for i, r := range text {
		units++
		if r > 0xffff {
			units++
		}
		if units > 1024 {
			text = text[:i]
			break
		}
	}
	return &telegram.MediaOptions{Silent: true, ParseMode: "plain", Caption: text}
}
