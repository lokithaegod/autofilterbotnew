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
main { max-width: 25rem; margin: 12vh auto 0; padding: 1.5rem; }
h1 { font-size: 1.75rem; }
label { display: block; margin-bottom: .5rem; }
a, button, input { box-sizing: border-box; display: block; width: 100%; padding: .8rem; border-radius: .5rem; font: inherit; }
input { margin-bottom: .75rem; border: 1px solid #657880; }
a, button { background: #096449; color: white; border: 0; text-align: center; text-decoration: none; }
</style>
</head>
<body><main>
<h1>Support Cine Buddy</h1>
{{if .Link}}
<p>Send ₹{{.Amount}} to {{.Payee}}.</p>
<a href="{{.Link}}">Open UPI app</a>
<p>If the app doesn’t open, open this page in your phone’s browser.</p>
{{else}}
{{if .Invalid}}<p role="alert">Enter a positive amount with up to two decimal places.</p>{{end}}
<form method="get" action="/donate/upi">
<label for="amount">Amount in rupees</label>
<input id="amount" name="amount" inputmode="decimal" maxlength="15" required>
<button type="submit">Continue</button>
</form>
{{end}}
<p><a href="{{.SupportURL}}">Payment trouble? Contact Admin</a></p>
</main></body>
</html>`))

// DonationUPIHTTP hands off to a UPI app after a user taps the payment link.
func DonationUPIHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	var page struct {
		Amount     string
		Link       template.URL
		Invalid    bool
		SupportURL string
		Payee      string
	}
	page.SupportURL = donationSupportURL
	page.Payee = donationUPIID
	if r.URL.Query().Has("amount") {
		page.Amount = strings.TrimSpace(r.URL.Query().Get("amount"))
		page.Invalid = !donationAmount.MatchString(page.Amount) || strings.Trim(page.Amount, "0.") == ""
		if !page.Invalid {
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
