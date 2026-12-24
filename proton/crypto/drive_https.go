//go:build !vmfixture

package main

/*
#cgo LDFLAGS: -lcurl
#include <curl/curl.h>
#include <stdlib.h>
#include <string.h>
struct drive_sink {char *out; size_t len,cap;};
static size_t receiveDrive(char *p,size_t size,size_t count,void *context) {
    struct drive_sink *s=context;
    if(!size || count>(s->cap-s->len)/size) return 0;
    size_t n=size*count;
    memcpy(s->out+s->len,p,n);
    s->len+=n;
    return n;
}
static int driveHeader(struct curl_slist **list,const char *line) {
    struct curl_slist *next=curl_slist_append(*list,line);
    if(!next)return 0;
    *list=next;
    return 1;
}
#define DSET(k,v) do {if(curl_easy_setopt(c,k,v)!=CURLE_OK)goto done;}while(0)
static long driveTransferC(char *url,char *method,char *uid,char *auth,char *data,size_t n,char *out,size_t cap,size_t *size) {
    CURL *c=curl_easy_init();
    if (!c) return 0;
    long code=0;
    struct curl_slist *headers=NULL;
    curl_mime *mime=NULL;
    struct drive_sink sink={out,0,cap};
    if(!driveHeader(&headers,auth)) goto done;
    if (*uid) {
        if(!driveHeader(&headers,uid) || !driveHeader(&headers,"Accept: application/vnd.protonmail.v1+json") ||
           !driveHeader(&headers,"Content-Type: application/json") || !driveHeader(&headers,"x-pm-appversion: Other")) goto done;
    }
    DSET(CURLOPT_URL,url);
    DSET(CURLOPT_USERAGENT,"VultiMail/0.1");
    DSET(CURLOPT_HTTPHEADER,headers);
    DSET(CURLOPT_FOLLOWLOCATION,0L);
    DSET(CURLOPT_PROXY,"");
    DSET(CURLOPT_NETRC,(long)CURL_NETRC_IGNORED);
    DSET(CURLOPT_SSL_VERIFYPEER,1L);
    DSET(CURLOPT_SSL_VERIFYHOST,2L);
    DSET(CURLOPT_SSLVERSION,(long)CURL_SSLVERSION_TLSv1_2);
    DSET(CURLOPT_NOSIGNAL,1L);
    DSET(CURLOPT_CONNECTTIMEOUT,8L);
    DSET(CURLOPT_TIMEOUT,25L);
    DSET(CURLOPT_WRITEFUNCTION,receiveDrive);
    DSET(CURLOPT_WRITEDATA,&sink);
    if (n && *uid) {
        DSET(CURLOPT_CUSTOMREQUEST,method);
        DSET(CURLOPT_POSTFIELDSIZE,(long)n);
        DSET(CURLOPT_POSTFIELDS,data);
    } else if(*uid && !strcmp(method,"DELETE")) {
        DSET(CURLOPT_CUSTOMREQUEST,"DELETE");
    } else if(n) {
        mime=curl_mime_init(c);
        if(!mime) goto done;
        curl_mimepart *part=curl_mime_addpart(mime);
        if(!part || curl_mime_name(part,"Block") || curl_mime_filename(part,"blob") ||
           curl_mime_type(part,"application/octet-stream") || curl_mime_data(part,data,n)) goto done;
        DSET(CURLOPT_MIMEPOST,mime);
    }
    if(curl_easy_perform(c)!=CURLE_OK || curl_easy_getinfo(c,CURLINFO_RESPONSE_CODE,&code)!=CURLE_OK) code=0;
    *size=sink.len;
done:
    curl_easy_cleanup(c);
    curl_mime_free(mime);
    for(struct curl_slist *h=headers;h;h=h->next) memset(h->data,0,strlen(h->data));
    curl_slist_free_all(headers);
    return code;
}
*/
import "C"
import "unsafe"

func driveTransfer(q driveWire, target string, data []byte) (int, []byte) {
	auth, uid := "pm-storage-token: "+q.Token, ""
	if q.Storage == "" {
		auth, uid = "Authorization: Bearer "+q.Token, "x-pm-uid: "+q.UID
	}
	url, method, h1, h2 := C.CString(target), C.CString(q.Method), C.CString(uid), C.CString(auth)
	defer C.free(unsafe.Pointer(url))
	defer C.free(unsafe.Pointer(method))
	defer C.free(unsafe.Pointer(h1))
	defer C.free(unsafe.Pointer(h2))
	defer C.memset(unsafe.Pointer(h2), 0, C.size_t(len(auth)))
	out := make([]byte, 8<<20)
	var size C.size_t
	code := C.driveTransferC(url, method, h1, h2, (*C.char)(unsafe.Pointer(unsafe.SliceData(data))), C.size_t(len(data)), (*C.char)(unsafe.Pointer(&out[0])), C.size_t(len(out)), &size)
	return int(code), out[:size]
}
