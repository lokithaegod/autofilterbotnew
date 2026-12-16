package core

import (
	"bytes"
	"context"
	"errors"
	"image"
	_ "image/jpeg"
	_ "image/png"
	"io"
	"net/http"
	"net/url"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"github.com/makiuchi-d/gozxing"
	"github.com/makiuchi-d/gozxing/multi/qrcode"
)

const maxDonationQRBytes = 4 * 1024 * 1024

func donationQRFormat(data []byte) (string, error) {
	cfg, format, err := image.DecodeConfig(bytes.NewReader(data))
	if err != nil || cfg.Width > 4096 || cfg.Height > 4096 {
		return "", errors.New("use a PNG or JPEG up to 4096 pixels per side")
	}
	img, _, err := image.Decode(bytes.NewReader(data))
	if err != nil {
		return "", errors.New("could not read the image")
	}
	bitmap, err := gozxing.NewBinaryBitmapFromImage(img)
	if err != nil {
		return "", errors.New("could not read the QR code")
	}
	results, err := qrcode.NewQRCodeMultiReader().DecodeMultiple(bitmap, map[gozxing.DecodeHintType]any{gozxing.DecodeHintType_TRY_HARDER: true})
	if err != nil || len(results) != 1 {
		return "", errors.New("the image must contain one readable QR code")
	}
	payment, err := url.Parse(results[0].GetText())
	if err != nil || payment.Scheme != "upi" || payment.Host != "pay" || payment.User != nil {
		return "", errors.New("the QR code must contain a UPI payment link")
	}
	params, err := url.ParseQuery(payment.RawQuery)
	if err != nil || len(params["pa"]) != 1 || params.Get("pa") != donationUPIID {
		return "", errors.New("the QR code must pay " + donationUPIID)
	}
	return format, nil
}

func SetDonationQR(bot *gotgbot.Bot, ctx *ext.Context) error {
	if !privateAdminOnly(bot, ctx) {
		return nil
	}
	msg := ctx.Message
	reply := func(s string) error {
		_, err := msg.Reply(bot, s, nil)
		return err
	}
	imageMessage := msg.ReplyToMessage
	var fileID string
	if imageMessage != nil {
		if imageMessage.Document != nil {
			fileID = imageMessage.Document.FileId
		} else if photos := imageMessage.Photo; len(photos) > 0 {
			fileID = photos[len(photos)-1].FileId
		}
	}
	if fileID == "" {
		return reply("Send your Navi QR as an image file, then reply to it with /setdonationqr.")
	}
	work, cancel := context.WithTimeout(_app.Ctx, 20*time.Second)
	defer cancel()
	file, err := bot.GetFileWithContext(work, fileID, nil)
	if err != nil || file == nil || file.FilePath == "" {
		return reply("Could not retrieve the QR image from Telegram. Upload it again and retry.")
	}
	if file.FileSize > maxDonationQRBytes {
		return reply("Choose a QR image smaller than 4 MB.")
	}
	req, err := http.NewRequestWithContext(work, http.MethodGet, file.URL(bot, nil), nil)
	if err != nil {
		return reply("Could not open the Telegram file.")
	}
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		return reply("Could not download the Telegram file. Please retry.")
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return reply("Telegram could not provide the QR image. Please retry.")
	}
	data, err := io.ReadAll(io.LimitReader(res.Body, maxDonationQRBytes+1))
	if err != nil || len(data) > maxDonationQRBytes {
		return reply("Could not read the QR file. Use an image smaller than 4 MB.")
	}
	format, err := donationQRFormat(data)
	if err != nil {
		return reply("QR rejected. " + err.Error() + ".")
	}
	if err := _app.DB.SaveDonationQR(work, data, format); err != nil {
		return reply("Could not save the QR image. Please retry.")
	}
	return reply("QR saved and verified for " + donationUPIID + ". Send /donate to see it.")
}
