package core

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestDonationUPIHTTP(t *testing.T) {
	for _, tc := range []struct {
		query  string
		status int
		want   string
	}{
		{"", http.StatusOK, `name="amount"`},
		{"?amount=1", http.StatusOK, "upi://pay?am=1&amp;cu=INR&amp;pa=sonateappen%40nyes"},
		{"?amount=5", http.StatusOK, "upi://pay?am=5&amp;cu=INR"},
		{"?amount=10", http.StatusOK, "upi://pay?am=10&amp;cu=INR"},
		{"?amount=50", http.StatusOK, "upi://pay?am=50&amp;cu=INR"},
		{"?amount=12.50", http.StatusOK, "upi://pay?am=12.50&amp;cu=INR"},
		{"?amount=0.00", http.StatusBadRequest, "Enter a positive amount"},
		{"?amount=1%26pa%3Dother", http.StatusBadRequest, "Enter a positive amount"},
	} {
		rec := httptest.NewRecorder()
		DonationUPIHTTP(rec, httptest.NewRequest(http.MethodGet, "/donate/upi"+tc.query, nil))
		if rec.Code != tc.status || !strings.Contains(rec.Body.String(), tc.want) {
			t.Errorf("%q returned status %d, expected %d and %q in body", tc.query, rec.Code, tc.status, tc.want)
		}
	}
}

func TestDonationPaymentPageShowsQRAndAmount(t *testing.T) {
	page := httptest.NewRecorder()
	DonationUPIHTTP(page, httptest.NewRequest(http.MethodGet, "/donate/upi?amount=5", nil))
	if !strings.Contains(page.Body.String(), `<img src="/donate/upi/qr"`) ||
		!strings.Contains(page.Body.String(), "Enter ₹5 when prompted.") {
		t.Fatal("payment page must show the QR and chosen amount")
	}
	qr := httptest.NewRecorder()
	DonationQRHTTP(qr, httptest.NewRequest(http.MethodGet, "/donate/upi/qr", nil))
	if qr.Header().Get("Content-Type") != "image/png" || string(qr.Body.Bytes()) != string(donationQR) {
		t.Fatal("QR endpoint did not serve the embedded fallback image")
	}
}

func TestRazorpayPresetPage(t *testing.T) {
	rec := httptest.NewRecorder()
	DonationUPIHTTP(rec, httptest.NewRequest(http.MethodGet, "/donate/upi?method=razorpay&amount=5", nil))
	body := rec.Body.String()
	if rec.Code != http.StatusOK || !strings.Contains(body, "Enter ₹5 on the Razorpay page.") ||
		!strings.Contains(body, donationRazorpayURL) || strings.Contains(body, "upi://") {
		t.Fatal("preset page must show the chosen amount and Razorpay checkout")
	}
}
