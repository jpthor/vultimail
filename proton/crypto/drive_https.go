//go:build !vmfixture

package main

/*
#cgo LDFLAGS: -L${SRCDIR}/../build -lvmhttp -lssl -lcrypto -lpthread -ldl
#include <stdlib.h>
#include <string.h>
#include "../vmhttp/exchange.h"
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
	host, path, verb, lines := C.CString(u.Hostname()), C.CString(u.RequestURI()), C.CString(q.Method), C.CString(headers)
	defer C.free(unsafe.Pointer(host))
	defer C.free(unsafe.Pointer(path))
	defer C.free(unsafe.Pointer(verb))
	defer C.free(unsafe.Pointer(lines))
	defer C.memset(unsafe.Pointer(lines), 0, C.size_t(len(headers)))
	var out *C.uint8_t
	var meta [3]C.uint64_t
	if C.vm_exchange_alloc(host, path, verb, lines, (*C.uint8_t)(unsafe.Pointer(unsafe.SliceData(data))), C.size_t(len(data)), &out, 8<<20, &meta[0], 8, 25) != 1 {
		return 0, nil
	}
	defer C.vm_exchange_free(out, C.size_t(meta[1]))
	return int(meta[0]), C.GoBytes(unsafe.Pointer(out), C.int(meta[1]))
}
