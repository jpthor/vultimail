package main

import (
	"encoding/base64"
	"encoding/json"
	"net/url"
	"regexp"
	"strconv"
	"strings"
)

type driveWire struct {
	Method, Route, Token, UID, Storage, Block string
	Body                                      json.RawMessage
}

// Enforce a second boundary at the transport. Only the owner's fixed JSON
// endpoints receive a Proton UID/bearer token. Storage receives only a block token.
var driveRead = regexp.MustCompile(`^/drive/shares(/[a-zA-Z0-9_=-]{1,512}(/(links/[a-zA-Z0-9_=-]{1,512}(/revisions/[a-zA-Z0-9_=-]{1,512}/verification)?|folders/[a-zA-Z0-9_=-]{1,512}/children\?Page=[0-9]{1,3}&PageSize=100|files/[a-zA-Z0-9_=-]{1,512}/revisions/[a-zA-Z0-9_=-]{1,512}\?FromBlockIndex=[0-9]{1,3}&PageSize=50))?)?$`)
var drivePost = regexp.MustCompile(`^/drive/(blocks|shares/[a-zA-Z0-9_=-]{1,512}/(files|folders|folders/[a-zA-Z0-9_=-]{1,512}/(trash_multiple|delete_multiple)))$`)
var driveVolumeDelete = regexp.MustCompile(`^/drive/v2/volumes/[a-zA-Z0-9_=-]{1,512}/(trash_multiple|trash/delete_multiple)$`)
var singleLink = regexp.MustCompile(`^\{"LinkIDs":\["[a-zA-Z0-9_=-]{1,512}"\]\}$`)
var drivePut = regexp.MustCompile(`^/drive/shares/[a-zA-Z0-9_=-]{1,512}/(links/[a-zA-Z0-9_=-]{1,512}/(rename|move)|files/[a-zA-Z0-9_=-]{1,512}/revisions/[a-zA-Z0-9_=-]{1,512})$`)
var driveAudience = regexp.MustCompile(`^/drive/(v2/shares/[a-zA-Z0-9_=-]{1,512}/(members|invitations|external-invitations)|shares/[a-zA-Z0-9_=-]{1,512}/urls)$`)
var driveInvite = regexp.MustCompile(`^/drive/v2/shares/[a-zA-Z0-9_=-]{1,512}/(invitations|external-invitations)$`)
var driveMember = regexp.MustCompile(`^/drive/v2/shares/[a-zA-Z0-9_=-]{1,512}/(members|invitations|external-invitations)/[a-zA-Z0-9_=-]{1,512}$`)
var driveHost = regexp.MustCompile(`^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+(proton\.me|protonmail\.ch|protonusercontent\.com)$`)

func drivePrintable(value string) bool {
	if len(value) == 0 || len(value) > 8192 {
		return false
	}
	for _, c := range value {
		if c <= 32 || c >= 127 {
			return false
		}
	}
	return true
}

func driveStorageAllowed(raw string) bool {
	if !drivePrintable(raw) || strings.ContainsAny(raw, "\\#") {
		return false
	}
	u, err := url.Parse(raw)
	return err == nil && u.Scheme == "https" && u.User == nil && len(u.Hostname()) <= 253 && driveHost.MatchString(strings.ToLower(u.Hostname())) && (u.Host == u.Hostname() || u.Host == u.Hostname()+":443")
}

func driveHTTP(r *Request) []byte {
	var q driveWire
	if json.Unmarshal([]byte(r.Data), &q) != nil || !drivePrintable(q.Token) {
		return nil
	}
	if q.Storage != "" {
		if !driveStorageAllowed(q.Storage) || q.Route != "" || q.UID != "" || q.Body != nil {
			return nil
		}
		data, err := base64.StdEncoding.DecodeString(q.Block)
		if err != nil || len(data) > 4<<20+65536 || !((q.Method == "GET" && len(data) == 0) || (q.Method == "POST" && len(data) > 0)) {
			return nil
		}
		code, body := driveTransfer(q, q.Storage, data)
		if q.Method == "GET" {
			if code != 200 || len(body) == 0 || len(body) > 4<<20+65536 {
				return nil
			}
			return []byte(base64.StdEncoding.EncodeToString(body))
		}
		if code >= 200 && code < 300 {
			return []byte("ok")
		}
		return nil
	}
	if !drivePrintable(q.UID) || len(q.UID) > 512 || q.Block != "" || len(q.Body) > 1<<20 {
		return nil
	}
	switch q.Method {
	case "GET":
		if (!driveRead.MatchString(q.Route) && !driveAudience.MatchString(q.Route)) || q.Body != nil {
			return nil
		}
	case "POST":
		if driveVolumeDelete.MatchString(q.Route) {
			if !singleLink.Match(q.Body) {
				return nil
			}
		} else if (!drivePost.MatchString(q.Route) && !driveInvite.MatchString(q.Route)) || len(q.Body) == 0 || q.Body[0] != '{' {
			return nil
		}
	case "DELETE":
		if !driveMember.MatchString(q.Route) || q.Body != nil {
			return nil
		}
	case "PUT":
		if (!drivePut.MatchString(q.Route) && !driveMember.MatchString(q.Route)) || len(q.Body) == 0 || q.Body[0] != '{' {
			return nil
		}
	default:
		return nil
	}
	code, body := driveTransfer(q, "https://mail.proton.me/api"+q.Route, q.Body)
	if code == 401 && q.Method == "GET" {
		return []byte("unauthorized")
	}
	// Keep errors distinct from successful replies. Only report a status
	// for permanent deletions, never the provider message or body.
	if q.Method == "POST" && (strings.HasSuffix(q.Route, "/delete_multiple") || driveVolumeDelete.MatchString(q.Route)) && code >= 400 && code <= 599 {
		return []byte(`{"Code":0,"HTTP":` + strconv.Itoa(code) + "}")
	}
	if code < 200 || code >= 300 || !json.Valid(body) || strings.Contains(string(body), q.Token) {
		return nil
	}
	return body
}
