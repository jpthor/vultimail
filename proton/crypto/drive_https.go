//go:build !vmfixture

package main

/*
#cgo LDFLAGS: -L${SRCDIR}/../build -lvmhttp -lssl -lcrypto -lpthread -ldl
#include "../build/vmhttp.h"
*/
import "C"
import (
	"bytes"
	"mime/multipart"
	"net/url"
	"unsafe"
)

// driveHTTP validates host, token, method, path and body before this call.
func driveTransfer(q driveWire, target string, data []byte) (int, []byte) {
	u, err := url.Parse(target)
	if err != nil || u.Scheme != "https" || u.User != nil {
		return 0, nil
	}
	headers := "User-Agent: VultiMail/0.1\r\n"
	if q.Storage == "" {
		if u.Host != "mail.proton.me" {
			return 0, nil
		}
		headers += "Authorization: Bearer " + q.Token + "\r\nx-pm-uid: " + q.UID + "\r\nAccept: application/vnd.protonmail.v1+json\r\nContent-Type: application/json\r\nx-pm-appversion: Other\r\n"
	} else {
		if !driveStorageAllowed(target) {
			return 0, nil
		}
		headers += "pm-storage-token: " + q.Token + "\r\n"
		if len(data) > 0 {
			var b bytes.Buffer
			w := multipart.NewWriter(&b)
			part, err := w.CreateFormFile("Block", "blob")
			if err != nil {
				return 0, nil
			}
			if _, err = part.Write(data); err != nil || w.Close() != nil {
				return 0, nil
			}
			headers += "Content-Type: " + w.FormDataContentType() + "\r\n"
			data = b.Bytes()
		}
	}
	host, path := u.Hostname(), u.RequestURI()
	ptr := func(s string) *C.uint8_t { return (*C.uint8_t)(unsafe.Pointer(unsafe.StringData(s))) }
	var state [6]C.uint64_t
	defer C.vm_proton_drop(&state[0], 6)
	var meta [3]C.uint64_t
	var buf [16384]C.uint8_t
	if C.vmhttp_drive(ptr(host), C.size_t(len(host)), ptr(path), C.size_t(len(path)), ptr(q.Method), C.size_t(len(q.Method)),
		ptr(headers), C.size_t(len(headers)), (*C.uint8_t)(unsafe.Pointer(unsafe.SliceData(data))), C.size_t(len(data)),
		&buf[0], C.size_t(len(buf)), &meta[0], 3, &state[0], 6) != 1 || meta[1] > 8<<20 {
		return 0, nil
	}
	if meta[1] <= C.uint64_t(len(buf)) {
		return int(meta[0]), C.GoBytes(unsafe.Pointer(&buf[0]), C.int(meta[1]))
	}
	out := make([]byte, int(meta[1]))
	if C.vm_proton_finish((*C.uint8_t)(unsafe.Pointer(&out[0])), C.size_t(len(out)), &state[0], 6) != meta[1] {
		return 0, nil
	}
	return int(meta[0]), out
}
