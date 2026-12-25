package core

import (
	"context"
	"regexp"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

var aliasEpisodeSuffix = regexp.MustCompile(`(?i)\s+(s[0-9]{1,2}e[0-9]{1,3}|[0-9]{1,2}x[0-9]{1,3})$`)

func normalizeTitleAlias(s string) string {
	return strings.Join(strings.Fields(autofilter.Sanitize(s)), " ")
}

func splitTitleAliasQuery(query string) (string, string) {
	query = normalizeTitleAlias(query)
	if title, season, _ := functions.SplitSeasonQuery(query); season != "" {
		return title, " " + season
	}
	if parts := aliasEpisodeSuffix.FindStringSubmatchIndex(query); parts != nil {
		return query[:parts[0]], query[parts[0]:]
	}
	return query, ""
}

type aliasLookup func(string) (string, error)

func resolveTitleAlias(query string, lookup aliasLookup) (string, error) {
	title, suffix := splitTitleAliasQuery(query)
	if title == "" || lookup == nil {
		return "", nil
	}
	target, err := lookup(title)
	if err != nil {
		return "", err
	}
	if target != "" && target != title {
		return target + suffix, nil
	}
	return "", nil
}

func lookupTitleAlias(ctx context.Context) aliasLookup {
	return newAliasLookup(ctx, _app.DB.FindTitleAlias)
}

// Only a successful empty lookup means no mapping. Allow a second read
// after a transient failure without exceeding the caller's deadline.
func newAliasLookup(ctx context.Context, find func(context.Context, string) (string, error)) aliasLookup {
	return func(alias string) (string, error) {
		var err error
		for _, budget := range []time.Duration{2 * time.Second, 3 * time.Second} {
			if ctx.Err() != nil {
				return "", ctx.Err()
			}
			attempt, cancel := context.WithTimeout(ctx, budget)
			var title string
			title, err = find(attempt, alias)
			cancel()
			if err == nil {
				return title, nil
			}
		}
		return "", err
	}
}

func ManageTitleAliases(bot *gotgbot.Bot, ctx *ext.Context) error {
	m := ctx.Message
	if m == nil || m.From == nil || !privateAdminOnly(bot, ctx) {
		return nil
	}
	dbCtx, cancel := context.WithTimeout(_app.Ctx, 5*time.Second)
	defer cancel()
	command := strings.SplitN(strings.ToLower(ctx.Args()[0]), "@", 2)[0]
	arg := commandArgument(m.Text)
	var reply string
	var err error
	switch command {
	case "/addalias":
		left, right, ok := strings.Cut(arg, "|")
		alias, title := normalizeTitleAlias(left), normalizeTitleAlias(right)
		_, aliasSuffix := splitTitleAliasQuery(alias)
		_, titleSuffix := splitTitleAliasQuery(title)
		if !ok || strings.Contains(right, "|") || len(alias) < 2 || len(title) < 2 ||
			len(alias) > 100 || len(title) > 100 || alias == title || aliasSuffix != "" || titleSuffix != "" {
			reply = "Use /addalias Alternate title | Indexed title. Use the series or movie title without episode or season numbers."
			break
		}
		err = _app.DB.SaveTitleAlias(dbCtx, alias, title)
		reply = "Saved title alias: " + alias + " → " + title
	case "/delalias":
		alias := normalizeTitleAlias(arg)
		if alias == "" {
			reply = "Use /delalias followed by the alternate title."
			break
		}
		var deleted bool
		deleted, err = _app.DB.DeleteTitleAlias(dbCtx, alias)
		reply = "No saved alias matched that title."
		if deleted {
			reply = "Removed title alias: " + alias
		}
	case "/aliases":
		rows, lookupErr := _app.DB.ListTitleAliases(dbCtx, normalizeTitleAlias(arg))
		err = lookupErr
		reply = "No more saved title aliases."
		if len(rows) > 0 {
			var lines []string
			for _, row := range rows[:min(12, len(rows))] {
				lines = append(lines, row.Alias+" → "+row.Title)
			}
			if len(rows) > 12 {
				lines = append(lines, "", "Next page: /aliases "+rows[11].Alias)
			}
			reply = strings.Join(lines, "\n")
		}
	}
	if err != nil {
		_app.Log.Warn("admin title alias command failed", zap.Error(err))
		reply = "Could not update or read title aliases. Try again shortly."
	}
	_, err = m.Reply(bot, reply, nil)
	return err
}
