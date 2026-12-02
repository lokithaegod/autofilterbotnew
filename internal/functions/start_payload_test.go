package functions

import "testing"

func TestDecodeStartPayload(t *testing.T) {
	for _, token := range []string{"+/8=", "-_8"} {
		decoded, err := DecodeStartPayload(token)
		if err != nil || string(decoded) != "\xfb\xff" {
			t.Fatalf("DecodeStartPayload(%q) = %x, %v", token, decoded, err)
		}
	}
}
