package core

import (
	"html/template"
	"net/http"
	"net/url"
	"regexp"
	"strings"
)

const donationPageURL = "https://autofilterbotnew-ioi4.onrender.com/donate/upi"

var donationAmount = regexp.MustCompile(`^[0-9]{1,12}(\.[0-9]{1,2})?$`)

var donationUPIPage = template.Must(template.New("donation").Parse(`<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Support Cine Buddy</title>
<style>
body { margin: 0; background: #f3f6f8; color: #142931; font: 17px system-ui, sans-serif; }
main { max-width: 25rem; margin: 1rem auto 0; padding: 1.5rem; }
h1 { font-size: 1.75rem; }
img { display: block; width: min(100%, 19rem); max-height: 28rem; object-fit: contain; margin: 1rem auto; }
label { display: block; margin-bottom: .5rem; }
a, button, input { box-sizing: border-box; display: block; width: 100%; padding: .8rem; border-radius: .5rem; font: inherit; }
input { margin-bottom: .75rem; border: 1px solid #657880; }
a, button { margin-top: .6rem; background: #096449; color: white; border: 0; text-align: center; text-decoration: none; }
</style>
</head>
<body><main>
<h1>Support Cine Buddy</h1>
<p>Cine Buddy is operated by Sonat Eappen.</p>
<a href="{{.RazorpayURL}}">Pay with Razorpay</a>
<p>Enter {{if and .Amount (not .Invalid)}}₹{{.Amount}}{{else}}your amount{{end}} on the Razorpay page.</p>
{{if not .RazorpayOnly}}
{{if .Link}}
<p>Send ₹{{.Amount}} to {{.Payee}}.</p>
<img src="/donate/upi/qr" alt="Donation QR for {{.Payee}}">
<p>Scan this QR in your UPI app, or save it and open it from your UPI app’s gallery. Enter ₹{{.Amount}} when prompted.</p>
<a href="/donate/upi/qr" download>Save QR</a>
<details>
<summary>Open a UPI app directly</summary>
<a href="{{.Link}}">Open UPI app</a>
<p>If the app declines the link, use the QR above.</p>
</details>
{{else}}
{{if .Invalid}}<p role="alert">Enter a positive amount with up to two decimal places.</p>{{end}}
<form method="get" action="/donate/upi">
<label for="amount">Amount in rupees</label>
<input id="amount" name="amount" inputmode="decimal" maxlength="15" required>
<button type="submit">Continue</button>
</form>
{{end}}
{{end}}
<p><a href="{{.SupportURL}}">Payment trouble? Contact Admin</a></p>
</main></body>
</html>`))

// DonationUPIHTTP shows the QR and selected amount.
func DonationUPIHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	var page struct {
		Amount       string
		Link         template.URL
		Invalid      bool
		SupportURL   string
		RazorpayURL  string
		RazorpayOnly bool
		Payee        string
	}
	page.SupportURL = donationSupportURL
	page.RazorpayURL = donationRazorpayURL
	page.RazorpayOnly = r.URL.Query().Get("method") == "razorpay"
	page.Payee = donationUPIID
	if r.URL.Query().Has("amount") {
		page.Amount = strings.TrimSpace(r.URL.Query().Get("amount"))
		page.Invalid = !donationAmount.MatchString(page.Amount) || strings.Trim(page.Amount, "0.") == ""
		if !page.Invalid && !page.RazorpayOnly {
			query := url.Values{
				"pa": {donationUPIID},
				"pn": {"Cine Buddy"},
				"am": {page.Amount},
				"cu": {"INR"},
			}
			// The scheme and recipient are fixed, and all fields are URL-encoded.
			page.Link = template.URL("upi://pay?" + query.Encode())
		}
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	if page.Invalid {
		w.WriteHeader(http.StatusBadRequest)
	}
	_ = donationUPIPage.Execute(w, page)
}

// DonationQRHTTP serves the same QR used in the bot.
func DonationQRHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	image, format := currentDonationQR(r.Context())
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Content-Type", "image/"+format)
	if r.Method == http.MethodGet {
		_, _ = w.Write(image)
	}
}
