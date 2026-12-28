package model

import (
	"fmt"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"html"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestChannelInviteDelivery(t *testing.T) {
	const line = `🎬 കൂടുതൽ സിനിമകൾക്കും സീരീസുകൾക്കുമായി നമ്മുടെ ചാനലുകളിൽ ജോയിൻ ചെയ്യൂ 👇

⚜️ <b>Join <a href="https://t.me/Cine_budd_y">@Cine_budd_y</a></b>
⚜️ <b>Join <a href="https://t.me/cinebuddy2nd">@cinebuddy2nd</a></b>`
	const body = "<i>Aindham Vedham S01 E01.mkv</i>\n\n<b>📂 File Size</b>: <code>444.72 MB</code>"
	for _, warn := range []string{"<blockquote>⚠️ Delete in 5 minutes</blockquote>", "<blockquote><b><i>⚠️ Delete in 5 minutes</i></b></blockquote>", ""} {
		want := body + "\n\n" + line
		if warn != "" {
			want += "\n\n" + warn
		}
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if got := r.FormValue("caption"); got != want || !strings.EqualFold(r.FormValue("parse_mode"), "html") || !strings.Contains(r.FormValue("reply_markup"), "close") {
				t.Errorf("unexpected delivery %q", got)
			}
			fmt.Fprint(w, `{"ok":true,"result":{"message_id":1,"chat":{"id":11,"type":"private"},"date":1}}`)
		}))
		bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
		if err != nil {
			t.Fatal(err)
		}
		f := File{FileType: FileTypeDocument, FileId: "existing-media"}
		opts := &SendFileOpts{Caption: body + "\n" + warn, Keyboard: [][]gotgbot.InlineKeyboardButton{{{Text: "Delete", CallbackData: "close"}}}}
		for i := 0; i < 2; i++ {
			if _, err := f.Send(bot, 11, opts); err != nil {
				t.Fatal(err)
			}
		}
		server.Close()
		if withChannelInvite(want) != want {
			t.Fatal("duplicate invite")
		}
	}
}
func TestLongInviteCaption(t *testing.T) {
	const warning = "<blockquote>⚠️ Delete in 5 minutes</blockquote>"
	got := withChannelInvite("<i>" + strings.Repeat("മ&amp;", 490) + "</i>\n" + warning)
	if !strings.HasSuffix(got, channelInvite+"\n\n"+warning) || len([]rune(html.UnescapeString(captionTag.ReplaceAllString(got, "")))) != 1024 || strings.Contains(got, "<i>") {
		t.Fatal("long caption fallback")
	}
}
