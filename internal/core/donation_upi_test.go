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
		{"?amount=1", http.StatusOK, "upi://pay?am=1&amp;cu=INR&amp;pa=cinebuddy%40naviaxis"},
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
