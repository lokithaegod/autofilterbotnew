package model

import (
	"html"
	"regexp"
	"strings"
	"unicode/utf8"
)

const channelInvite = `🎬 കൂടുതൽ സിനിമകൾക്കും സീരീസുകൾക്കുമായി നമ്മുടെ ചാനലുകളിൽ ജോയിൻ ചെയ്യൂ 👇

⚜️ <b>Join <a href="https://t.me/Cine_budd_y">@Cine_budd_y</a></b>
⚜️ <b>Join <a href="https://t.me/cinebuddy2nd">@cinebuddy2nd</a></b>`

var captionTag = regexp.MustCompile(`</?[a-zA-Z][^>]*>`)

// Apply the invite only to outgoing file captions, after mux-specific formatting.
func withChannelInvite(caption string) string {
	if strings.Contains(caption, channelInvite) {
		return caption
	}
	body := strings.TrimSpace(caption)
	suffix := channelInvite
	if i := strings.LastIndex(body, "<blockquote>"); i >= 0 && strings.Contains(body[i:], "⚠") && strings.HasSuffix(body, "</blockquote>") {
		suffix += "\n\n" + body[i:]
		body = strings.TrimSpace(body[:i])
	}
	if body == "" {
		return suffix
	}
	result := body + "\n\n" + suffix
	if utf8.RuneCountInString(result) <= 1024 {
		return result
	}
	// Never cut an HTML entity or leave a formatting tag open in a long template.
	plain := func(s string) string { return html.UnescapeString(captionTag.ReplaceAllString(s, "")) }
	room := 1024 - utf8.RuneCountInString(plain(suffix)) - 2
	text := []rune(plain(body))
	if len(text) <= room {
		return result
	}
	if room < 1 {
		return caption
	}
	return html.EscapeString(string(text[:room-1])) + "…\n\n" + suffix
}

func fileDetails(name, size string) string {
	return "📦 <b>File Name — " + html.EscapeString(name) + "</b>\n\n📂 <b>File Size — " + html.EscapeString(size) + "</b>"
}
