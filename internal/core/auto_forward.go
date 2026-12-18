package core

import (
	"errors"
	"fmt"
	"net/url"
	"path"
	"slices"
	"strconv"
	"strings"
	"sync"

	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

var forwardRoutesMu sync.Mutex

const autoForwardUsage = "Use /autoforward add <source> <destination>, /autoforward list, or /autoforward <pause|resume|remove> <source> <destination>.\nUse /autoforward set <source> <destination> <types|extensions|skipwords|minbytes|maxbytes|caption|button> <value>. Use - to clear a setting. Lists use commas. Button format: Label | https://example.com."

func ManageAutoForward(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg := ctx.Message
	if msg == nil || msg.Chat.Type != "private" || !_app.AuthAdmin(ctx) {
		return nil
	}
	reply := func(s string) error { _, err := msg.Reply(bot, s, nil); return err }
	args := strings.Fields(msg.Text)
	if len(args) < 2 {
		return reply(autoForwardUsage)
	}
	forwardRoutesMu.Lock()
	defer forwardRoutesMu.Unlock()
	cfg, err := _app.DB.GetConfig(bot.Id)
	if err != nil {
		return err
	}
	if args[1] == "list" {
		lines := []string{"Saved auto-forward routes"}
		for _, route := range cfg.ForwardRoutes {
			status := "active"
			if route.Paused {
				status = "paused"
			}
			lines = append(lines, fmt.Sprintf("%d → %d (%s, last copied #%d)", route.Source, route.Destination, status, route.LastPost))
		}
		if len(lines) == 1 {
			return reply("No auto-forward routes are saved.")
		}
		return reply(strings.Join(lines, "\n"))
	}
	if len(args) < 4 {
		return reply(autoForwardUsage)
	}
	source, err := resolveForwardChannel(bot, args[2])
	if err != nil {
		return reply("I couldn't access the source channel. Use its @username or -100 ID and add the bot to it.")
	}
	destination, err := resolveForwardChannel(bot, args[3])
	if err != nil || source.Id == destination.Id {
		return reply("Choose a different destination channel that the bot can access.")
	}
	routes := cfg.ForwardRoutes
	i := slices.IndexFunc(routes, func(route config.ForwardRoute) bool {
		return route.Source == source.Id && route.Destination == destination.Id
	})
	if args[1] == "add" {
		if i >= 0 {
			return reply("That route already exists.")
		}
		if source.HasProtectedContent {
			return reply("Telegram forwarding is disabled for the source channel.")
		}
		for _, route := range routes {
			if route.Destination == source.Id || route.Source == destination.Id {
				return reply("Choose a route that does not chain through another forwarding route.")
			}
		}
		routes = append(routes, config.ForwardRoute{Source: source.Id, Destination: destination.Id})
	} else {
		if i < 0 {
			return reply("That route does not exist.")
		}
		switch args[1] {
		case "pause":
			routes[i].Paused = true
		case "resume":
			routes[i].Paused = false
		case "remove":
			routes = slices.Delete(routes, i, i+1)
		case "set":
			if len(args) < 6 {
				return reply(autoForwardUsage)
			}
			if err := setForwardOption(&routes[i], args[4], strings.Join(args[5:], " ")); err != nil {
				return reply(err.Error())
			}
		default:
			return reply(autoForwardUsage)
		}
	}
	if err := _app.DB.UpdateConfig(bot.Id, "forward_routes", routes); err != nil {
		return err
	}
	return reply("Auto-forward settings saved. Active routes copy new posts. Use /forwardfiles for existing posts.")
}

func resolveForwardChannel(bot *gotgbot.Bot, value string) (*gotgbot.ChatFullInfo, error) {
	var chat *gotgbot.ChatFullInfo
	var err error
	if name, ok := strings.CutPrefix(value, "@"); ok {
		chat, err = functions.GetChatFromUsername(bot, name)
	} else if id, parseErr := strconv.ParseInt(value, 10, 64); parseErr == nil && strings.HasPrefix(value, "-100") {
		chat, err = bot.GetChat(id, nil)
	}
	if err != nil || chat == nil || chat.Type != "channel" {
		return nil, fmt.Errorf("invalid channel")
	}
	return chat, nil
}

func setForwardOption(route *config.ForwardRoute, key, value string) error {
	if value == "-" {
		value = ""
	}
	var values []string
	for item := range strings.SplitSeq(strings.ToLower(value), ",") {
		if item = strings.TrimSpace(item); item != "" {
			values = append(values, item)
		}
	}
	switch key {
	case "types":
		for _, item := range values {
			if !slices.Contains([]string{"text", "document", "video", "animation", "photo", "audio", "voice", "video_note", "sticker", "poll", "other"}, item) {
				return fmt.Errorf("unknown message type %q", item)
			}
		}
		route.Types = values
	case "extensions":
		for i := range values {
			values[i] = strings.TrimPrefix(values[i], ".")
		}
		route.Extensions = values
	case "skipwords":
		route.Keywords = values
	case "minbytes", "maxbytes":
		var size int64
		if value != "" {
			var err error
			size, err = strconv.ParseInt(value, 10, 64)
			if err != nil || size < 0 {
				return fmt.Errorf("enter a nonnegative size in bytes")
			}
		}
		if key == "minbytes" {
			route.MinBytes = size
		} else {
			route.MaxBytes = size
		}
		if route.MaxBytes > 0 && route.MinBytes > route.MaxBytes {
			return fmt.Errorf("minimum size must be at or below maximum size")
		}
	case "caption":
		if len([]rune(value)) > 1024 {
			return fmt.Errorf("captions can contain up to 1024 characters")
		}
		route.Caption = value
	case "button":
		label, target, _ := strings.Cut(value, "|")
		label, target = strings.TrimSpace(label), strings.TrimSpace(target)
		if value != "" {
			parsed, err := url.Parse(target)
			if err != nil || parsed.Scheme != "https" || parsed.Hostname() == "" || parsed.User != nil || label == "" {
				return fmt.Errorf("use Button label | https://example.com")
			}
		}
		route.ButtonText, route.ButtonURL = label, target
	default:
		return fmt.Errorf("unknown forwarding option")
	}
	return nil
}

func AutoForwardPost(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg := ctx.Update.ChannelPost
	if msg == nil || msg.HasProtectedContent {
		return nil
	}
	forwardRoutesMu.Lock()
	defer forwardRoutesMu.Unlock()
	cfg, err := _app.DB.GetConfig(bot.Id)
	if err != nil {
		return err
	}
	var copyErrors error
	for i, route := range cfg.ForwardRoutes {
		if route.Source != msg.Chat.Id || route.Paused || (msg.MessageId == route.LastPost || slices.Contains(route.RecentPosts, msg.MessageId)) || !forwardPostMatches(route, msg) {
			continue
		}
		opts := &gotgbot.CopyMessageOpts{DisableNotification: true}
		if route.Caption != "" && msg.Text == "" {
			opts.Caption = &route.Caption
		}
		if route.ButtonURL != "" {
			opts.ReplyMarkup = gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{{Text: route.ButtonText, Url: route.ButtonURL}}}}
		}
		if _, err := bot.CopyMessage(route.Destination, route.Source, msg.MessageId, opts); err != nil {
			copyErrors = errors.Join(copyErrors, fmt.Errorf("copy channel post %d to %d: %w", msg.MessageId, route.Destination, err))
			continue
		}
		cfg.ForwardRoutes[i].LastPost = msg.MessageId
		recent := append(route.RecentPosts, msg.MessageId)
		const recentPostLimit = 100
		if len(recent) > recentPostLimit {
			recent = recent[len(recent)-recentPostLimit:]
		}
		cfg.ForwardRoutes[i].RecentPosts = recent
		if err := _app.DB.UpdateConfig(bot.Id, "forward_routes", cfg.ForwardRoutes); err != nil {
			return err
		}
	}
	return copyErrors
}

func forwardPostMatches(route config.ForwardRoute, msg *gotgbot.Message) bool {
	kind, name, size := forwardPostMedia(msg)
	if len(route.Types) != 0 && !slices.Contains(route.Types, kind) {
		return false
	}
	extension := strings.TrimPrefix(strings.ToLower(path.Ext(name)), ".")
	if len(route.Extensions) != 0 && !slices.Contains(route.Extensions, extension) {
		return false
	}
	if size < route.MinBytes || route.MaxBytes > 0 && size > route.MaxBytes {
		return false
	}
	text := strings.ToLower(msg.Text + "\n" + msg.Caption + "\n" + name)
	for _, keyword := range route.Keywords {
		if strings.Contains(text, keyword) {
			return false
		}
	}
	return true
}

func forwardPostMedia(msg *gotgbot.Message) (kind, name string, size int64) {
	switch {
	case msg.Animation != nil:
		return "animation", msg.Animation.FileName, msg.Animation.FileSize
	case msg.Document != nil:
		return "document", msg.Document.FileName, msg.Document.FileSize
	case msg.Video != nil:
		return "video", msg.Video.FileName, msg.Video.FileSize
	case msg.Audio != nil:
		return "audio", msg.Audio.FileName, msg.Audio.FileSize
	case len(msg.Photo) != 0:
		return "photo", "", msg.Photo[len(msg.Photo)-1].FileSize
	case msg.Voice != nil:
		return "voice", "", msg.Voice.FileSize
	case msg.VideoNote != nil:
		return "video_note", "", msg.VideoNote.FileSize
	case msg.Sticker != nil:
		return "sticker", "", msg.Sticker.FileSize
	case msg.Poll != nil:
		return "poll", "", 0
	case msg.Text != "":
		return "text", "", 0
	default:
		return "other", "", 0
	}
}
