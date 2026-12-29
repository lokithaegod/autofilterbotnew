package index

import (
	"context"
	"errors"
)

// A failed Connect can panic in gogram's deferred GetMe call. Do not
// propagate Telegram response data, credentials or panic text to the user.
func safeLogin(login func() error) (err error) {
	defer func() {
		if recover() != nil {
			err = errors.New("Telegram login returned an unexpected response")
		}
	}()
	return login()
}

// Disconnect alone allows a pending reader to reconnect. Permanently stop
// failed sessions and only hand off successfully authenticated clients.
func connectParticipant(ctx context.Context, login func() error, stop func() error) error {
	if err := safeLogin(login); err != nil {
		_ = stop()
		if cooldown, ok := err.(loginCooldown); ok {
			return cooldown
		}
		return errors.New("direct Telegram login failed")
	}
	if err := ctx.Err(); err != nil {
		_ = stop()
		return err
	}
	return nil
}
