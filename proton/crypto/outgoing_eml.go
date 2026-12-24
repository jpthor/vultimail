package main

import (
	"bytes"
	"encoding/base64"
	"fmt"
	"mime"
	"mime/multipart"
	"net/textproto"
	"strings"
	"time"
)

type forwardedPart struct {
	Name string
	Data []byte
}

// Export a fresh MIME representation with a short, fixed list of headers.
// No original transport headers, HTML, BCC values or attachment MIME hints.
func outgoingEML(in outgoingInput) []byte {
	if in.From == "" || len(in.Files) > 10 || in.Date < 0 || in.Date > 9223372036 {
		return nil
	}
	header := func(s string) bool { return !strings.ContainsAny(s, "\x00\r\n") }
	if !header(in.Subject) || !header(in.From) {
		return nil
	}
	var buf bytes.Buffer
	fmt.Fprintf(&buf, "From: %s\r\n", in.From)
	for _, field := range []struct {
		key    string
		values []string
	}{{"To", in.To}, {"Cc", in.Cc}} {
		if len(field.values) == 0 {
			continue
		}
		buf.WriteString(field.key + ": ")
		for index, email := range field.values {
			if !header(email) {
				return nil
			}
			if index > 0 {
				buf.WriteString(",\r\n ")
			}
			buf.WriteString(email)
		}
		buf.WriteString("\r\n")
	}
	subject := mime.BEncoding.Encode("UTF-8", in.Subject)
	if !strings.HasPrefix(subject, "=?") && len(subject) > 970 {
		return nil
	}
	fmt.Fprintf(&buf, "Subject: %s\r\nDate: %s\r\nMIME-Version: 1.0\r\n", strings.ReplaceAll(subject, "?= =?", "?=\r\n =?"), time.Unix(in.Date, 0).UTC().Format(time.RFC1123Z))
	writer := multipart.NewWriter(&buf)
	fmt.Fprintf(&buf, "Content-Type: multipart/mixed; boundary=\"%s\"\r\n\r\n", writer.Boundary())
	add := func(h textproto.MIMEHeader, data []byte) bool {
		h.Set("Content-Transfer-Encoding", "base64")
		part, err := writer.CreatePart(h)
		if err != nil {
			return false
		}
		encoded := base64.StdEncoding.EncodeToString(data)
		for len(encoded) > 0 {
			n := min(76, len(encoded))
			if _, err := part.Write([]byte(encoded[:n] + "\r\n")); err != nil {
				return false
			}
			encoded = encoded[n:]
		}
		return buf.Len() <= mailFileLimit
	}
	plain := textproto.MIMEHeader{}
	plain.Set("Content-Type", "text/plain; charset=utf-8")
	if !add(plain, []byte(in.Text)) {
		return nil
	}
	for _, file := range in.Files {
		if file.Name == "" || !header(file.Name) {
			return nil
		}
		disposition := mime.FormatMediaType("attachment", map[string]string{"filename": file.Name})
		if disposition == "" || len(disposition) > 960 {
			return nil
		}
		h := textproto.MIMEHeader{}
		h.Set("Content-Type", "application/octet-stream")
		h.Set("Content-Disposition", disposition)
		if !add(h, file.Data) {
			return nil
		}
	}
	if writer.Close() != nil || buf.Len() > mailFileLimit {
		return nil
	}
	return []byte(base64.StdEncoding.EncodeToString(buf.Bytes()))
}
