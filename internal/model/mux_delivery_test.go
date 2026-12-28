package model

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"path"
	"testing"

	"github.com/PaulSonOfLars/gotgbot/v2"
)

func TestMuxDelivery(t *testing.T) {
	const name = "@Cine_budd_y.Rang.De.Basanti.2006.HIN.720p.BluRay.x265.mkv"
	const expected = name + "\n\n(Malayalam subtitle ✅)\n\n" + channelInvite
	const previous = "<i>search name</i>\nFile Size: 1 GB\nDeletion warning"
	for _, kind := range []string{FileTypeDocument, FileTypeVideo} {
		t.Run(kind, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				method := map[string]string{FileTypeDocument: "sendDocument", FileTypeVideo: "sendVideo"}[kind]
				if path.Base(r.URL.Path) != method || r.FormValue(kind) != "existing-media" || r.FormValue("caption") != expected || r.FormValue("protect_content") == "true" || r.FormValue("reply_markup") == "" {
					t.Errorf("unexpected %s delivery: %q", kind, r.FormValue("caption"))
				}
				fmt.Fprint(w, `{"ok":true,"result":{"message_id":1,"chat":{"id":11,"type":"private"},"date":1}}`)
			}))
			defer server.Close()
			bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
			if err != nil {
				t.Fatal(err)
			}
			credit := cineBuddyMuxCredit
			f := File{ChatId: PremiumChannelID, OriginalFileName: name, FileName: "search name", FileType: kind, FileId: "existing-media", Caption: &credit}
			_, err = f.Send(bot, 11, &SendFileOpts{Caption: previous, Keyboard: [][]gotgbot.InlineKeyboardButton{{{Text: "Report", CallbackData: "report"}}}})
			if err != nil {
				t.Fatal(err)
			}
		})
	}
	for _, f := range []File{
		{ChatId: -123, FileType: FileTypeDocument, OriginalFileName: name},
		{FileType: FileTypeVideo, OriginalFileName: name},
		{ChatId: PremiumChannelID, FileType: FileTypeDocument, OriginalFileName: "subtitle.srt"},
		{ChatId: PremiumChannelID, FileType: FileTypeAudio, OriginalFileName: "audio.mp3"},
	} {
		if got := f.deliveryCaption(previous); got != previous {
			t.Errorf("changed ordinary caption %q", got)
		}
	}
	legacy := File{ChatId: PremiumChannelID, FileType: FileTypeDocument, FileName: "A&B <test>.MKV"}
	if got := legacy.deliveryCaption(previous); got != "A&amp;B &lt;test&gt;.MKV\n\n(Malayalam subtitle ✅)" {
		t.Errorf("legacy name %q", got)
	}
}
