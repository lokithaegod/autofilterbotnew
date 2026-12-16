package core

import "testing"

func TestDonationQRFormat(t *testing.T) {
	format, err := donationQRFormat(donationQR)
	if err != nil || format != "png" {
		t.Fatalf("embedded QR did not pass validation: %q, %v", format, err)
	}
	if _, err := donationQRFormat([]byte("invalid image")); err == nil {
		t.Fatal("accepted an invalid image")
	}
}
