//go:build !vmfixture

package main

import (
	"io"
	"net/http"
	"strings"
	"time"
)

func postInvite(origin, proof string) string {
	if !validInviteOrigin(origin) {
		return ""
	}
	client := http.Client{Timeout: 10 * time.Second,
		Transport:     &http.Transport{DisableCompression: true, DisableKeepAlives: true, MaxResponseHeaderBytes: 32768},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	res, err := client.Post(origin+"/family/join", "application/octet-stream", strings.NewReader(proof))
	if err != nil {
		return ""
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return ""
	}
	label, err := io.ReadAll(io.LimitReader(res.Body, 65))
	if err != nil {
		return ""
	}
	return string(label)
}
