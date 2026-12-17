package core

import (
	"context"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

const subtitleUploadLimit = 2_000_000_000

type subtitleMuxer struct {
	ownerID int64
	mu      sync.Mutex
	job     subtitleJob
}

type subtitleJob struct {
	videoID  string
	name     string
	promptID int64
	expires  time.Time
	running  bool
}

func newSubtitleMuxer(owner string) *subtitleMuxer {
	id, err := strconv.ParseInt(strings.TrimSpace(owner), 10, 64)
	if err != nil || id <= 0 {
		return nil
	}
	return &subtitleMuxer{ownerID: id}
}

func (m *subtitleMuxer) isOwner(msg *gotgbot.Message) bool {
	return msg != nil && msg.Chat.Type == "private" && msg.From != nil && msg.From.Id == m.ownerID
}

func (m *subtitleMuxer) start(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg := ctx.Message
	if !m.isOwner(msg) {
		return ext.EndGroups
	}
	if bot.GetAPIURL(nil) == gotgbot.DefaultAPIURL {
		return subtitleReply(bot, msg, "Movie muxing requires a local Telegram Bot API server.")
	}
	if _, err := exec.LookPath("ffmpeg"); err != nil {
		return subtitleReply(bot, msg, "FFmpeg is missing on the bot host.")
	}

	video := msg.ReplyToMessage
	var fileID, name string
	var size int64
	if video != nil && video.Video != nil {
		fileID, name, size = video.Video.FileId, video.Video.FileName, video.Video.FileSize
		if name == "" {
			name = "movie.mp4"
		}
	} else if video != nil && video.Document != nil {
		fileID, name, size = video.Document.FileId, video.Document.FileName, video.Document.FileSize
	}
	extension := strings.ToLower(filepath.Ext(name))
	if fileID == "" || (extension != ".mp4" && extension != ".mkv") {
		return subtitleReply(bot, msg, "Reply to an MP4 or MKV movie with /softmux.")
	}
	if size >= subtitleUploadLimit {
		return subtitleReply(bot, msg, "The movie is too large to return through Telegram. Choose a movie under 2,000 MB.")
	}

	m.mu.Lock()
	defer m.mu.Unlock()
	if m.job.running {
		return subtitleReply(bot, msg, "A movie is already being processed.")
	}
	prompt, err := msg.Reply(bot, "Reply to this message with an .srt or .ass subtitle file within 10 minutes.", &gotgbot.SendMessageOpts{
		ReplyMarkup: gotgbot.ForceReply{ForceReply: true},
	})
	if err != nil {
		return err
	}
	m.job = subtitleJob{videoID: fileID, name: name, promptID: prompt.MessageId, expires: time.Now().Add(10 * time.Minute)}
	return ext.EndGroups
}

func (m *subtitleMuxer) isSubtitleReply(msg *gotgbot.Message) bool {
	if !m.isOwner(msg) || msg.ReplyToMessage == nil || msg.Document == nil {
		return false
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.job.promptID == msg.ReplyToMessage.MessageId
}

func (m *subtitleMuxer) receive(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg := ctx.Message
	if !m.isOwner(msg) || msg.ReplyToMessage == nil || msg.Document == nil {
		return nil
	}
	m.mu.Lock()
	job := m.job
	switch {
	case job.promptID != msg.ReplyToMessage.MessageId:
		m.mu.Unlock()
		return nil
	case job.running:
		m.mu.Unlock()
		return ext.EndGroups
	case time.Now().After(job.expires):
		m.mu.Unlock()
		return subtitleReply(bot, msg, "This request expired. Reply to the movie with /softmux again.")
	}
	extension := strings.ToLower(filepath.Ext(msg.Document.FileName))
	if extension != ".srt" && extension != ".ass" {
		m.mu.Unlock()
		return subtitleReply(bot, msg, "Send the subtitle as an .srt or .ass file.")
	}
	m.job.running = true
	m.mu.Unlock()
	defer func() {
		m.mu.Lock()
		m.job = subtitleJob{}
		m.mu.Unlock()
	}()

	_, _ = msg.Reply(bot, "Downloading the movie and adding subtitles…", nil)
	status := muxAndUploadSubtitle(bot, msg.Chat.Id, job, msg.Document.FileId)
	if status != "" {
		return subtitleReply(bot, msg, status)
	}
	return ext.EndGroups
}

func subtitleReply(bot *gotgbot.Bot, msg *gotgbot.Message, text string) error {
	if _, err := msg.Reply(bot, text, nil); err != nil {
		return err
	}
	return ext.EndGroups
}

func muxAndUploadSubtitle(bot *gotgbot.Bot, chatID int64, job subtitleJob, subtitleID string) string {
	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Minute)
	defer cancel()
	fileOpts := &gotgbot.GetFileOpts{RequestOpts: &gotgbot.RequestOpts{Timeout: 20 * time.Minute}}
	video, err := bot.GetFileWithContext(ctx, job.videoID, fileOpts)
	if err != nil {
		return "Telegram could not download the movie."
	}
	subtitle, err := bot.GetFileWithContext(ctx, subtitleID, fileOpts)
	if err != nil {
		return "Telegram could not download the subtitle."
	}
	for _, path := range []string{video.FilePath, subtitle.FilePath} {
		info, err := os.Stat(path)
		if !filepath.IsAbs(path) || err != nil || !info.Mode().IsRegular() {
			return "The bot and local Telegram Bot API server need access to the same files."
		}
	}

	dir, err := os.MkdirTemp("", "softmux-")
	if err != nil {
		return "Could not create temporary storage for the movie."
	}
	defer os.RemoveAll(dir)
	output := filepath.Join(dir, "subtitled.mkv")
	args := []string{"-nostdin", "-v", "error", "-i", video.FilePath, "-i", subtitle.FilePath,
		"-map", "1:s:0", "-map", "0:v", "-map", "0:a?"}
	if strings.EqualFold(filepath.Ext(job.name), ".mkv") {
		args = append(args, "-map", "0:s?", "-map", "0:t?")
	}
	args = append(args, "-c", "copy", "-disposition:s", "-default", "-disposition:s:0", "+default", output)
	if err := exec.CommandContext(ctx, "ffmpeg", args...).Run(); err != nil {
		return "FFmpeg could not add the subtitles. Check the movie and subtitle files and available disk space."
	}
	info, err := os.Stat(output)
	if err != nil {
		return "Could not read the finished movie."
	}
	if info.Size() > subtitleUploadLimit {
		return "The finished MKV exceeds Telegram’s 2,000 MB upload limit."
	}
	uri := (&url.URL{Scheme: "file", Path: output}).String()
	_, err = bot.SendDocumentWithContext(ctx, chatID, gotgbot.InputFileByID(uri), &gotgbot.SendDocumentOpts{
		RequestOpts: &gotgbot.RequestOpts{Timeout: 20 * time.Minute},
	})
	if err != nil {
		return "Telegram could not upload the finished movie."
	}
	return ""
}
