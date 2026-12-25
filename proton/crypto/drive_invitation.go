package main

import (
	"encoding/base64"
	"strings"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// Rewrap only the passphrase session key of a share signed by this account.
// The share's private key, session key, and plaintext never leave this bridge.
func pgpSignedRewrap(owner *pgp.KeyRing, q *driveArgs) []byte {
	if q.Context == "" || len(q.Context) > 128 || len(q.Name) > 255 || strings.ContainsAny(q.Name, "\r\n") {
		return nil
	}
	message, err := pgp.NewPGPMessageFromArmored(q.Data)
	if err != nil {
		return nil
	}
	parts, err := message.SplitMessage()
	if err != nil {
		return nil
	}
	session, err := owner.DecryptSessionKey(parts.GetBinaryKeyPacket())
	if err != nil {
		return nil
	}
	defer session.Clear()
	plain, err := session.Decrypt(parts.GetBinaryDataPacket())
	if err != nil {
		return nil
	}
	defer clear(plain.GetBinary())
	sig, err := pgp.NewPGPSignatureFromArmored(q.Hash)
	if err != nil || owner.VerifyDetached(plain, sig, pgp.GetUnixTime()) != nil {
		return nil
	}

	if q.Name != "" {
		if q.Public != "" {
			return nil
		}
		payload := []byte(q.Name + base64.StdEncoding.EncodeToString(session.Key))
		defer clear(payload)
		signed, err := owner.SignDetachedWithContext(pgp.NewPlainMessage(payload), pgp.NewSigningContext(q.Context, true))
		if err != nil {
			return nil
		}
		return driveJSON(map[string]any{"Signature": signed.GetBinary()})
	}
	if !strings.HasPrefix(q.Public, "-----BEGIN PGP PUBLIC KEY BLOCK-----") {
		return nil
	}
	recipient, err := pgp.NewKeyFromArmored(q.Public)
	if err != nil || recipient.IsPrivate() || recipient.IsRevoked() || recipient.IsExpired() || !recipient.CanEncrypt() {
		return nil
	}
	ring, err := pgp.NewKeyRing(recipient)
	if err != nil {
		return nil
	}
	packet, err := ring.EncryptSessionKey(session)
	if err != nil {
		return nil
	}
	signed, err := owner.SignDetachedWithContext(pgp.NewPlainMessage(packet), pgp.NewSigningContext(q.Context, true))
	if err != nil {
		return nil
	}
	return driveJSON(map[string]any{"Packet": packet, "Signature": signed.GetBinary()})
}
