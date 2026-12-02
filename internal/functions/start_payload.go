package functions

import (
	"encoding/base64"
	"strings"
)

// DecodeStartPayload accepts both Telegram-safe tokens and legacy padded tokens.
func DecodeStartPayload(token string) ([]byte, error) {
	return base64.RawURLEncoding.DecodeString(NormalizeStartPayload(token))
}

// NormalizeStartPayload converts standard base64 to Telegram's start alphabet.
func NormalizeStartPayload(token string) string {
	token = strings.TrimRight(token, "=")
	token = strings.ReplaceAll(token, "+", "-")
	return strings.ReplaceAll(token, "/", "_")
}
