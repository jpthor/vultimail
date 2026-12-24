package main

import (
	"encoding/json"
	"net/mail"
	"regexp"
	"strconv"
	"time"
	"unicode"
)

// Only the owner supplies its clock. Blood checks the offset, calendar date
// and minimum lead time independently using the resolved IANA zone offset.
var zoneName = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*$`)

func outgoingClock(instant, zone string) []byte {
	if len(instant) > 25 || len(zone) > 128 || !zoneName.MatchString(zone) || zone == "Local" {
		return nil
	}
	at, err := time.Parse(time.RFC3339, instant)
	if err != nil {
		return nil
	}
	location, err := time.LoadLocation(zone)
	if err != nil {
		return nil
	}
	_, offset := at.In(location).Zone()
	out, _ := json.Marshal(struct {
		Now    int64
		Offset int
	}{time.Now().UnixMilli(), offset})
	return out
}

func outgoingNow() []byte { return []byte(strconv.FormatInt(time.Now().UnixMilli(), 10)) }

// Receive only a single ParsedHeaders value. Blood checks the resulting
// mailboxes again, removes the owner's aliases and enforces the address cap.
func outgoingReplyTo(header string) []byte {
	if len(header) == 0 || len(header) > 8192 {
		return nil
	}
	for _, r := range header {
		if !unicode.IsPrint(r) {
			return nil
		}
	}
	addresses, err := mail.ParseAddressList(header)
	if err != nil || len(addresses) == 0 || len(addresses) > 1000 {
		return nil
	}
	items := make([]string, 0, len(addresses))
	for _, addr := range addresses {
		items = append(items, addr.Address)
	}
	out, _ := json.Marshal(items)
	return out
}
