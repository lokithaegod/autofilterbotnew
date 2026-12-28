package core

import (
	"context"
	"fmt"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

type activity struct {
	user                 int64
	kind, name, language string
	day                  time.Time
}

var usageQueue = make(chan activity, 512)

func recordActivity(user int64, kind, name, lang string) {
	if name == "" || user <= 0 {
		return
	}
	select {
	case usageQueue <- activity{user, kind, shortText(name, 120), lang, requestDay(time.Now())}:
	default:
	}
}

func runMetrics(ctx context.Context) {
	initCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
	err := _app.DB.EnsureMetricIndexes(initCtx)
	cancel()
	if err != nil {
		_app.Log.Warn("analytics index failed", zap.Error(err))
		return
	}
	var lastSnapshot time.Time
	for {
		select {
		case <-ctx.Done():
			return
		case event := <-usageQueue:
			work, stop := context.WithTimeout(ctx, 4*time.Second)
			if !event.day.Equal(lastSnapshot) {
				if e := _app.DB.SnapshotSupporters(work, event.day); e == nil {
					lastSnapshot = event.day
				}
			}
			err := _app.DB.RecordUsage(work, event.day, event.user, event.kind, event.name, event.language)
			stop()
			if err != nil {
				_app.Log.Warn("analytics write failed", zap.Error(err))
			}
		}
	}
}

func analyticsPanel(ctx context.Context, days int) (string, inlineRows, error) {
	now := time.Now()
	start, end, label := (requestView{period: strconv.Itoa(days)}).window(now)
	usage, err := _app.DB.UsageSince(ctx, start)
	if err != nil {
		return "", nil, err
	}
	report, err := _app.DB.RequestStats(ctx, start, end, "")
	if err != nil {
		return "", nil, err
	}
	stats, err := _app.DB.PremiumStatistics(ctx, now)
	if err != nil {
		return "", nil, err
	}
	var b strings.Builder
	fmt.Fprintf(&b, "📊 %s · IST\n%d active user-days · %d searches · %d deliveries\n%d tracked misses · %d pending titles\n⭐ %d active supporters · %d expiring within 7 days\n", label, usage.Users, usage.Searches, usage.Deliveries, report.Searches, report.Pending, stats.Active, stats.Expiring)
	if n, day, e := _app.DB.SupporterBaseline(ctx, start); e == nil && !day.IsZero() {
		fmt.Fprintf(&b, "Supporter change since %s: %+d\n", day.In(availabilityIST).Format("02 Jan"), stats.Active-n)
	}
	section := func(name string, list []mongo.Metric) {
		fmt.Fprintf(&b, "\n%s\n", name)
		if len(list) == 0 {
			b.WriteString("No records yet\n")
		}
		for _, m := range list {
			fmt.Fprintf(&b, "%d · %s\n", m.Count, shortText(m.Name, 60))
		}
	}
	section("Top searches", usage.Top)
	section("Most delivered files", usage.Files)
	section("Requested audio filters", usage.Languages)
	pending := requestRows(report.Rows, mongo.Pending)
	var missing []mongo.Metric
	for _, row := range pending[:min(5, len(pending))] {
		missing = append(missing, mongo.Metric{Name: row.Item.Title, Count: int64(row.Searches)})
	}
	section("Unfilled requests", missing)
	b.WriteString("\nActivity starts at rollout. Active users counted once per IST day.")
	return b.String(), inlineRows{{action("Today", "insight|1"), action("7 days", "insight|7"), action("30 days", "insight|30")}, {action("Requests", "rq|list|1|pending|0|"), action("Alias ideas", "insight|ideas")}}, nil
}

func gaps(g seasonGroup, total int) string {
	high := 0
	for e := range g.episodes {
		high = max(high, e)
	}
	if total > 0 && total < high {
		return "Expected total is below the highest indexed episode."
	}
	var missing []string
	for e := 1; e <= max(total, high); e++ {
		if !g.episodes[e] {
			missing = append(missing, fmt.Sprintf("E%02d", e))
		}
	}
	summary := fmt.Sprintf("%s S%02d · %d distinct · %d extra releases", g.title, g.number, len(g.episodes), len(g.entries)-len(g.episodes))
	if total > 0 {
		summary += fmt.Sprintf(" · %.1f%%", 100*float64(len(g.episodes))/float64(total))
	} else {
		summary += fmt.Sprintf(" · through E%02d", high)
	}
	if len(missing) == 0 {
		return summary + "\nNo gaps in range."
	}
	return summary + fmt.Sprintf("\n%d gaps: ", len(missing)) + shortText(strings.Join(missing, ", "), 270)
}

func searchCount(p []autofilter.Files) int {
	n := 0
	for _, page := range p {
		n += len(page)
	}
	return n
}

func inspectTitle(ctx context.Context, arg string, test bool) (string, error) {
	raw, totalText, hasTotal := strings.Cut(arg, "|")
	total := 0
	if hasTotal {
		n, e := strconv.Atoi(strings.TrimSpace(totalText))
		if test || e != nil || n < 1 || n > 999 {
			return "Use /missingepisodes The Mentalist S01 | 23", nil
		}
		total = n
	}
	s := parseMovieSearch(normalizeTitleAlias(raw))
	if len(s.title) < 2 || len(s.title) > 100 {
		return "Add a title after the command.", nil
	}
	original := s.title
	alias, err := resolveTitleAlias(original, lookupTitleAlias(ctx).forYear(s.year))
	if err != nil {
		return "", err
	}
	if alias != "" {
		s.title = alias
	}
	r, err := indexedPages(ctx, s)
	if err != nil {
		return "", err
	}
	count := func(r *autofilter.SearchResult) int { return searchCount(r.Files) + searchCount(r.PremiumFiles) }
	hits := count(r)
	if test {
		if alias == "" {
			return fmt.Sprintf("No saved alias for %s. Original matches: %d", original, hits), nil
		}
		s.title = original
		direct, err := indexedPages(ctx, s)
		if err != nil {
			return "", err
		}
		priority := "Saved alias"
		if hits == 0 {
			priority = "Original (alias empty)"
			if count(direct) == 0 {
				priority = "Neither title matched"
			}
		}
		return fmt.Sprintf("%s → %s\nAlias matches: %d regular + %d premium\nOriginal matches: %d\nFirst usable route: %s\nCounts capped at 500 per section.", original, alias, searchCount(r.Files), searchCount(r.PremiumFiles), count(direct), priority), nil
	}
	if hits == 0 && alias != "" {
		s.title = original
		r, err = indexedPages(ctx, s)
		if err != nil {
			return "", err
		}
	}
	groups := seriesGroups(r)
	if len(groups) == 0 {
		return "No numbered seasons found.", nil
	}
	if total > 0 && len(groups) != 1 {
		return "Specify one season before | and its expected episode count.", nil
	}
	lines := []string{"📺 Indexed episodes · free + premium"}
	if searchCount(r.Files) >= 500 || searchCount(r.PremiumFiles) >= 500 {
		return "Result limit reached. Narrow the search to a single season before checking for gaps.", nil
	}
	for _, g := range groups {
		lines = append(lines, gaps(g, total))
	}
	if total == 0 {
		lines = append(lines, "Season end unknown. Example with a known total: /missingepisodes The Mentalist S01 | 23")
	}
	return strings.Join(lines, "\n\n"), nil
}

type aliasIdea struct {
	user         int64
	alias, title string
	expires      time.Time
}

var ideaStore = struct {
	sync.Mutex
	items map[string]aliasIdea
}{items: map[string]aliasIdea{}}

func saveIdea(v aliasIdea) string {
	ideaStore.Lock()
	defer ideaStore.Unlock()
	for k, item := range ideaStore.items {
		if time.Now().After(item.expires) {
			delete(ideaStore.items, k)
		}
	}
	id := functions.RandString(16)
	ideaStore.items[id] = v
	return id
}

func takeIdea(id string, user int64) (aliasIdea, bool) {
	ideaStore.Lock()
	defer ideaStore.Unlock()
	v, ok := ideaStore.items[id]
	if !ok || v.user != user || time.Now().After(v.expires) {
		return aliasIdea{}, false
	}
	delete(ideaStore.items, id)
	return v, true
}

func ideaTarget(alias string, titles []suggestedTitle) string {
	for _, candidate := range titles {
		words := strings.Fields(candidate.Normal)
		if len(words) < 2 {
			continue
		}
		var initials, short strings.Builder
		for _, w := range words {
			initials.WriteByte(w[0])
			if w != "lo" && w != "of" && w != "the" && w != "and" {
				short.WriteByte(w[0])
			}
		}
		if initials.String() == alias || (len(alias) >= 3 && short.String() == alias) {
			return candidate.Normal
		}
	}
	if len(alias) >= 4 {
		for _, t := range rankSuggestions(alias, titles) {
			if t.Normal != alias {
				return t.Normal
			}
		}
	}
	return ""
}

func aliasIdeas(ctx context.Context, user int64) (string, inlineRows, error) {
	start, end, _ := (requestView{period: "30"}).window(time.Now())
	report, err := _app.DB.RequestStats(ctx, start, end, "")
	if err != nil {
		return "", nil, err
	}
	files, err := _app.DB.SuggestionFilenames()
	if err != nil {
		return "", nil, err
	}
	titles := uniqueTitlesFromFilenames(files)
	var rows inlineRows
	pending := requestRows(report.Rows, mongo.Pending)
	for _, r := range pending[:min(40, len(pending))] {
		alias := r.Item.Title
		if _, suffix := splitTitleAliasQuery(alias); suffix != "" || len(alias) < 2 {
			continue
		}
		target := ideaTarget(alias, titles)
		if _, suffix := splitTitleAliasQuery(target); suffix != "" || len(target) < 2 || target == alias {
			continue
		}
		current, err := _app.DB.FindTitleAlias(ctx, alias)
		if err != nil {
			return "", nil, err
		}
		if current != "" {
			continue
		}
		rejected, err := _app.DB.SuggestionRejected(ctx, alias+"|"+target)
		if err != nil {
			return "", nil, err
		}
		if rejected {
			continue
		}
		token := saveIdea(aliasIdea{user, alias, target, time.Now().Add(15 * time.Minute)})
		rows = append(rows, []inlineButton{action(shortText(alias+" → "+target, 62), "ignore")}, []inlineButton{action("Approve", "idea|yes|"+token), action("Edit", "idea|edit|"+token), action("Reject", "idea|no|"+token)})
		if len(rows) >= 8 {
			break
		}
	}
	if len(rows) == 0 {
		return "No new candidates among recent unfilled requests. /addalias Alternate | Indexed title", nil, nil
	}
	return "Alias suggestions · last 30 days\nReview before approving. Existing mappings cannot be overwritten here. Buttons expire in 15 minutes.", rows, nil
}

func reviewIdea(ctx context.Context, user int64, a []string) (string, error) {
	if len(a) != 3 {
		return "Invalid action.", nil
	}
	v, ok := takeIdea(a[2], user)
	if !ok {
		return "Expired or already reviewed. Use /aliassuggestions.", nil
	}
	switch a[1] {
	case "edit":
		return "Edit the title and send this command:\n/addalias " + v.alias + " | " + v.title, nil
	case "no":
		return "Rejected " + v.alias + " → " + v.title, _app.DB.RejectSuggestion(ctx, v.alias+"|"+v.title)
	case "yes":
		r, err := indexedPages(ctx, movieSearch{title: v.title})
		if err != nil {
			return "", err
		}
		if len(r.Files)+len(r.PremiumFiles) == 0 {
			return "No indexed match. Alias not saved.", nil
		}
		added, err := _app.DB.InsertSuggestedAlias(ctx, v.alias, v.title)
		if err != nil {
			return "", err
		}
		if !added {
			return "An alias already exists. Check /testalias " + v.alias, nil
		}
		return "Saved " + v.alias + " → " + v.title, nil
	}
	return "Unknown action.", nil
}

func adminInsights(bot *gotgbot.Bot, ctx *ext.Context) error {
	if !privateAdminOnly(bot, ctx) {
		return nil
	}
	work, stop := context.WithTimeout(_app.Ctx, 25*time.Second)
	defer stop()
	user := ctx.EffectiveChat.Id
	var text, cmd, arg string
	var rows inlineRows
	var err error
	if c := ctx.CallbackQuery; c != nil {
		_, _ = c.Answer(bot, nil)
		a := strings.Split(c.Data, "|")
		if len(a) < 2 {
			return nil
		}
		cmd, arg = a[0], a[1]
		if cmd == "idea" {
			text, err = reviewIdea(work, user, a)
		} else if arg == "ideas" {
			cmd = "/aliassuggestions"
		}
	} else {
		cmd = strings.Split(ctx.Args()[0], "@")[0]
		arg = commandArgument(ctx.Message.Text)
	}
	switch cmd {
	case "/analytics", "insight":
		days := 1
		if arg == "7" {
			days = 7
		} else if arg == "30" {
			days = 30
		}
		text, rows, err = analyticsPanel(work, days)
	case "/testalias", "/missingepisodes":
		text, err = inspectTitle(work, arg, cmd == "/testalias")
	case "/aliassuggestions":
		text, rows, err = aliasIdeas(work, user)
	}
	if err != nil {
		_app.Log.Warn("admin insights unavailable", zap.Error(err))
		text = "Could not complete this check. Please retry."
	}
	return sendPanel(bot, user, text, rows)
}
