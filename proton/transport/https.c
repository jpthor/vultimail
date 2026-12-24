/* Length-delimited libcurl binding. Blood owns the route and session policy. */
#include <curl/curl.h>
#include <pthread.h>
#include <stdint.h>
#include <string.h>

#include "response.h"

static int add(struct curl_slist **headers, const char *name, const uint8_t *value, size_t n) {
    char line[8256];
    size_t base = strlen(name);
    if (base + n >= sizeof(line)) return 0;
    for (size_t i = 0; i < n; ++i) if (value[i] <= 32 || value[i] >= 127) return 0;
    memcpy(line, name, base);
    if (n) memcpy(line + base, value, n);
    line[base + n] = 0;
    struct curl_slist *next = curl_slist_append(*headers, line);
    erase(line, base + n);
    if (!next) return 0;
    *headers = next;
    return 1;
}

static pthread_once_t initialized = PTHREAD_ONCE_INIT;
static CURLcode init_result = CURLE_FAILED_INIT;
static void init(void) { init_result = curl_global_init(CURL_GLOBAL_DEFAULT); }

#define SET(option,value) do { if (curl_easy_setopt(curl, option, value) != CURLE_OK) goto done; } while (0)
uint64_t vm_proton_https(const uint8_t *uid, size_t uid_len,
                         const uint8_t *token, size_t token_len,
                         const uint8_t *route, size_t len, const uint8_t *body, size_t body_len,
                         uint8_t *out, size_t capacity, uint64_t *meta, size_t slots) {
    vm_proton_finish(NULL, 0);
    static const char origin[] = "https://mail.proton.me/api";
    char url[sizeof(origin)+2048];
    if (slots != 2 || !len || len > 2048 || route[0] != '/' || body_len > 8388608 ||
        uid_len > 512 || token_len > 8192 || capacity > 8388608) return 0;
    for (size_t i = 0; i < len; ++i)
        if (route[i] <= 32 || route[i] >= 127 || route[i] == '\\' || route[i] == '#') return 0;
    memcpy(url, origin, sizeof(origin)-1);
    memcpy(url+sizeof(origin)-1, route, len);
    url[sizeof(origin)-1+len] = 0;
    if (pthread_once(&initialized, init) || init_result != CURLE_OK) return 0;
    CURL *curl = curl_easy_init();
    if (!curl) return 0;
    struct curl_slist *headers = NULL;
    struct sink sink = {out, 0, capacity};
    uint64_t written = 0;
    long status = 0;
    if (!add(&headers, "Accept: application/vnd.protonmail.v1+json", NULL, 0) ||
        !add(&headers, "Content-Type: application/json", NULL, 0) ||
        !add(&headers, "x-pm-appversion: Other", NULL, 0) ||
        (uid_len && !add(&headers, "x-pm-uid: ", uid, uid_len)) ||
        (token_len && !add(&headers, "Authorization: Bearer ", token, token_len))) goto done;
    SET(CURLOPT_URL, url);
    SET(CURLOPT_USERAGENT, "VultiMail/0.1");
    SET(CURLOPT_HTTPHEADER, headers);
    SET(CURLOPT_FOLLOWLOCATION, 0L);
    SET(CURLOPT_PROXY, "");
    SET(CURLOPT_NETRC, (long)CURL_NETRC_IGNORED);
    SET(CURLOPT_SSL_VERIFYPEER, 1L);
    SET(CURLOPT_SSL_VERIFYHOST, 2L);
    SET(CURLOPT_SSLVERSION, (long)CURL_SSLVERSION_TLSv1_2);
#if LIBCURL_VERSION_NUM >= 0x075500
    SET(CURLOPT_PROTOCOLS_STR, "https");
#else
    SET(CURLOPT_PROTOCOLS, (long)CURLPROTO_HTTPS);
#endif
    SET(CURLOPT_NOSIGNAL, 1L);
    SET(CURLOPT_CONNECTTIMEOUT, 10L);
    SET(CURLOPT_TIMEOUT, 30L);
    SET(CURLOPT_WRITEFUNCTION, receive);
    SET(CURLOPT_WRITEDATA, &sink);
    if (meta[0]) {
        if (!uid_len || !token_len || meta[0]>3) goto done;
        SET(CURLOPT_CUSTOMREQUEST,meta[0]==1?"POST":meta[0]==2?"PUT":"DELETE");
        if (body_len) {
            SET(CURLOPT_POSTFIELDSIZE,(long)body_len);
            SET(CURLOPT_POSTFIELDS,(const char *)body);
        }
    } else if (!body_len && len == sizeof("/auth/v4") - 1 && !memcmp(route, "/auth/v4", len)) {
        if (!uid_len || !token_len) goto done;
        SET(CURLOPT_CUSTOMREQUEST, "DELETE");
    } else if (body_len) {
        if ((len >= sizeof("/mail/") - 1 && !memcmp(route, "/mail/", sizeof("/mail/") - 1)) ||
            (len >= sizeof("/contacts/v4/contacts/") - 1 && !memcmp(route, "/contacts/v4/contacts/", sizeof("/contacts/v4/contacts/") - 1))) {
            if (!uid_len || !token_len) goto done;
            SET(CURLOPT_CUSTOMREQUEST, "PUT");
        }
        SET(CURLOPT_POSTFIELDSIZE, (long)body_len);
        SET(CURLOPT_POSTFIELDS, (const char *)body);
    }
    CURLcode result = curl_easy_perform(curl);
    if (result != CURLE_OK) {
        if (result == CURLE_OPERATION_TIMEDOUT) meta[1] = UINT64_MAX - 2;
        goto done;
    }
    if (curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status) != CURLE_OK ||
        status < 200 || status > 599 || (status >= 300 && status < 400)) goto done;
    meta[0] = (uint64_t)status;
    written = sink.used;
#if LIBCURL_VERSION_NUM >= 0x074200
    curl_off_t delay = 0;
    if (curl_easy_getinfo(curl, CURLINFO_RETRY_AFTER, &delay) == CURLE_OK && delay > 0)
        meta[1] = (uint64_t)delay;
#endif
    if (status==200 && !strncmp(url+sizeof(origin)-1,"/mail/v4/attachments/",sizeof("/mail/v4/attachments/")-1))
        meta[1]=UINT64_MAX-1;
done:
    curl_easy_cleanup(curl);
    for (struct curl_slist *p = headers; p; p = p->next) erase(p->data, strlen(p->data));
    curl_slist_free_all(headers);
    if (!written) {
        if (pending) vm_proton_finish(NULL, 0);
        else erase(out, sink.used);
    }
    return written;
}
