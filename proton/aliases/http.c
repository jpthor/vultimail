// Routes come exclusively from the Blood transition planner.
#include <curl/curl.h>
#include <stdint.h>
#include <string.h>
struct sink { uint8_t *data; size_t len, cap; };
static size_t receive(char *p, size_t size, size_t count, void *arg) {
    struct sink *s = arg;
    if (!size || count > (s->cap - s->len) / size) return 0;
    memcpy(s->data + s->len, p, size * count);
    s->len += size * count;
    return size * count;
}
static void wipe(char *s) {
    volatile char *p = s;
    while (*p) *p++ = 0;
}
#define SET(k,v) do { if (curl_easy_setopt(c,k,v) != CURLE_OK) goto done; } while (0)
uint64_t vm_alias_fetch(const uint8_t *key, size_t n, const uint8_t *verb, size_t m,
                        const uint8_t *route, size_t len, const uint8_t *body, size_t b,
                        uint8_t *out, size_t cap) {
    char url[512] = "https://app.simplelogin.io/api/", method[8] = {0};
    char auth[4130] = "Authentication: ";
    if (!n || n>4096 || !m || m>=sizeof(method) || !len || len>400 ||
        b>65536 || cap!=1048576) return 0;
    for (size_t i=0;i<n;i++) if (key[i]<33 || key[i]>126) return 0;
    for (size_t i=0;i<len;i++) if (!route[i] ||
        !strchr("abcdefghijklmnopqrstuvwxyz0123456789/_?=",route[i])) return 0;
    memcpy(method,verb,m);
    if (strcmp(method,"GET") && strcmp(method,"POST") && strcmp(method,"PATCH") &&
        strcmp(method,"PUT") && strcmp(method,"DELETE")) return 0;
    memcpy(url+strlen(url),route,len);
    CURL *c = curl_easy_init();
    if (!c) return 0;
    memcpy(auth+strlen(auth),key,n);
    struct curl_slist *headers = curl_slist_append(NULL,auth);
    wipe(auth);
    long code=0;
    struct sink sink={out,0,cap};
    size_t result=0;
    if (!headers) goto done;
    struct curl_slist *next=curl_slist_append(headers,"Content-Type: application/json");
    if (!next) goto done;
    headers=next;
    SET(CURLOPT_URL,url);
    SET(CURLOPT_CUSTOMREQUEST,method);
    SET(CURLOPT_HTTPHEADER,headers);
    SET(CURLOPT_FOLLOWLOCATION,0L);
    SET(CURLOPT_PROXY,"");
    SET(CURLOPT_NETRC,(long)CURL_NETRC_IGNORED);
    SET(CURLOPT_SSL_VERIFYPEER,1L);
    SET(CURLOPT_SSL_VERIFYHOST,2L);
    SET(CURLOPT_SSLVERSION,(long)CURL_SSLVERSION_TLSv1_2);
    SET(CURLOPT_TIMEOUT,12L);
    SET(CURLOPT_WRITEFUNCTION,receive);
    SET(CURLOPT_WRITEDATA,&sink);
    if (b) {
        SET(CURLOPT_POSTFIELDSIZE,(long)b);
        SET(CURLOPT_POSTFIELDS,(const char *)body);
    }
    if (curl_easy_perform(c)!=CURLE_OK ||
        curl_easy_getinfo(c,CURLINFO_RESPONSE_CODE,&code)!=CURLE_OK ||
        code<200 || code>=300) goto done;
    if (!sink.len) { memcpy(out,"{}",2); sink.len=2; }
    result=sink.len;
done:
    curl_easy_cleanup(c);
    if (headers) wipe(headers->data);
    curl_slist_free_all(headers);
    return result;
}
