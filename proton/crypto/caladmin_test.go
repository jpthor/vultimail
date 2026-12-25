//go:build vmfixture

package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

const calendarContext = "calendar.sharing.invite"

func TestCalendarInvitationContext(t *testing.T) {
	requirePacketMock(t)
	pair := func(email string) (*pgp.KeyRing, string, string) {
		key := fixture[*pgp.Key](t)(pgp.GenerateKey("test", email, "x25519", 0))
		t.Cleanup(func() { key.ClearPrivateParams() })
		return fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(key)), fixture[string](t)(key.GetArmoredPublicKey()), lockedFixtureKey(t, key)
	}
	sender, from, senderKey := pair("sender@example.invalid")
	receiver, to, receiverKey := pair("receiver@example.invalid")
	text := []byte("fixture calendar passphrase")
	pass := driveWrap(sender, text, nil)
	req := Request{PrivateKey: senderKey, Passphrase: packetFixturePass, Op: "pgp_rewrap", Expected: calendarContext, Data: pass, Signature: driveSign(sender, text), Packet: to}
	var output struct {
		Signature string
		Packet    []byte
	}
	if json.Unmarshal(operation(&req), &output) != nil {
		t.Fatal("wrap invitation")
	}
	original := fixture[*pgp.PGPMessage](t)(pgp.NewPGPMessageFromArmored(pass))
	encrypted := fixture[*pgp.PGPSplitMessage](t)(original.SplitMessage())
	received := pgp.NewPGPSplitMessage(output.Packet, encrypted.GetBinaryDataPacket()).GetPGPMessage()
	incoming := Request{PrivateKey: receiverKey, Passphrase: packetFixturePass, Op: "pgp_countersign", Expected: calendarContext, Data: fixture[string](t)(received.GetArmored()), Signature: output.Signature, Packet: from}
	result := operation(&incoming)
	proof := fixture[*pgp.PGPSignature](t)(pgp.NewPGPSignatureFromArmored(string(result)))
	if receiver.VerifyDetached(pgp.NewPlainMessage(text), proof, pgp.GetUnixTime()) != nil {
		t.Fatal("failed to accept signed invitation")
	}
	incoming.Packet = to
	if operation(&incoming) != nil {
		t.Fatal("wrong sender accepted")
	}
	incoming.Packet = from
	session := fixture[*pgp.SessionKey](t)(receiver.DecryptSessionKey(output.Packet))
	defer clear(session.Key)
	for _, context := range []*pgp.SigningContext{pgp.NewSigningContext("another.context", true), pgp.NewSigningContext(calendarContext, false)} {
		sig := fixture[*pgp.PGPSignature](t)(sender.SignDetachedWithContext(pgp.NewPlainMessage(session.Key), context))
		incoming.Signature = fixture[string](t)(sig.GetArmored())
		if operation(&incoming) != nil {
			t.Fatal("wrong context accepted")
		}
	}
}

func TestCalendarAdmin(t *testing.T) {
	const owner = "fixture@example.invalid"
	const guest = "guest@example.invalid"
	scope := record{"worker_calendar": true, "worker_calendar_admin": true, "worker_event_edit": true, "calendar_id": "fixture-calendar", "senders": []string{owner}, "grants": []string{"send"}}
	dir, write, call := startContactFixture(t, scope, func(write func(string, record), ring *pgp.KeyRing) {
		key := fixture[*pgp.Key](t)(pgp.GenerateKey("guest", guest, "x25519", 0))
		defer key.ClearPrivateParams()
		write("keys.json", record{"Code": 1000, "RecipientType": 1, "Keys": []record{{"PublicKey": fixture[string](t)(key.GetArmoredPublicKey())}}})
		text := []byte("test calendar passphrase")
		write("bootstrap.json", record{"Code": 1000, "Passphrase": record{"MemberPassphrases": []record{{"MemberID": "self", "Passphrase": driveWrap(ring, text, nil), "Signature": driveSign(ring, text)}}}})
	})
	me := record{"AddressID": "addr", "ID": "self", "Email": owner, "Permissions": 127, "Color": "#123456", "Name": "Fixture"}
	write("calendars.json", record{"Code": 1000, "Calendars": []record{{"ID": "fixture-calendar", "Owner": record{"Email": owner}, "Members": []record{me}}}})
	write("user_settings.json", record{"Code": 1000, "CalendarUserSettings": record{"DefaultCalendarID": "other"}})
	member := record{"ID": "member", "Email": "other@example.invalid", "Permissions": 96}
	members := func() { write("members.json", record{"Code": 1000, "Members": []record{me, member}}) }
	members()
	write("calendar_invitations.json", record{"Code": 1000, "Invitations": []record{}})
	write("calendar_admin.json", record{"Code": 1000})
	view := call("calendar_access", record{})
	if view["is_owner"] != true || view["proton_default"] != false {
		t.Fatal("wrong calendar", view)
	}
	path := filepath.Join(dir, "calendar_admin.request")
	confirm := func(op string, req record) record {
		t.Helper()
		preview := call(op, req)
		if preview["requires_confirmation"] != true {
			t.Fatal("missing preview", op, preview)
		}
		if _, err := os.Stat(path); !os.IsNotExist(err) {
			t.Fatal("preview performed write")
		}
		req["confirmation"] = preview["confirmation"]
		result := call(op, req)
		if result == nil || call(op, req) != nil {
			t.Fatal("approval failed or replayed", op)
		}
		body := fixture[[]byte](t)(os.ReadFile(path))
		if os.Remove(path) != nil {
			t.Fatal("clear capture")
		}
		var event record
		if len(body) > 0 && json.Unmarshal(body, &event) != nil {
			t.Fatal("invalid payload")
		}
		return event
	}
	if confirm("set_calendar_preference", record{"action": "colour", "value": "Aabbcc"})["Color"] != "#AABBCC" {
		t.Fatal("wrong colour")
	}
	share := "manage_calendar_share"
	if call(share, record{"calendar": "default", "action": "invite", "access": "view", "recipient": owner})["request_error"] != "calendar-self" {
		t.Fatal("missing self-invite diagnostic")
	}
	req := record{"action": "change", "access": "edit", "calendar": "default", "recipient": "other@example.invalid"}
	review := call(share, req)
	req["confirmation"] = review["confirmation"]
	member["Permissions"] = 112
	members()
	if call(share, req) != nil {
		t.Fatal("accepted changed membership")
	}
	delete(req, "confirmation")
	member["Permissions"] = 96
	members()
	if confirm(share, req)["Permissions"] != float64(112) {
		t.Fatal("wrong access level")
	}
	if confirm(share, record{"calendar": "default", "action": "invite", "access": "view", "recipient": guest})["Signature"] == nil {
		t.Fatal("unsigned invite")
	}
	write("invitations.json", record{"Code": 1000, "Invitations": []record{{"CalendarInvitationID": "invitation", "CalendarID": "remote", "Calendar": record{"SenderEmail": guest, "Name": "Guest"}, "Status": 0, "Email": owner, "Permissions": 96}}})
	invites := call("list_calendar_shares", record{})
	if invites == nil {
		t.Fatal("missing invitations")
	}
	id := invites["invitations"].([]any)[0].(record)["invitation_id"]
	if call("respond_calendar_share", record{"action": "accept", "invitation_id": id}) != nil {
		t.Fatal("missing proof accepted")
	}
	confirm("respond_calendar_share", record{"action": "reject", "invitation_id": id})
}
