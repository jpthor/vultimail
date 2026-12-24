// Single-purpose multipart upload. The body and random boundary come from
// mime/multipart.Writer. No caller-controlled origins or redirect targets.
#include <stdint.h>
#include <string.h>
#include <stdlib.h>
#include <stdio.h>

#ifndef VM_MOCK
#include <curl/curl.h>
struct upload_reply { uint8_t *data; size_t used, cap; };
static size_t upload_receive(char *data, size_t size, size_t count, void *arg) {
    struct upload_reply *r=arg;
    if (!size || count>(r->cap-r->used)/size) return 0;
    memcpy(r->data+r->used,data,size*count);
    r->used+=size*count;
    return size*count;
}
static void clear_header(char *p) {
    volatile char *s=p;
    while (*s) *s++=0;
}
static int add_upload_header(struct curl_slist **headers,const char *tag,const uint8_t *value,size_t len) {
    char line[8300];
    size_t n=strlen(tag);
    if (n+len>=sizeof(line)) return 0;
    memcpy(line,tag,n);
    if(len) memcpy(line+n,value,len);
    line[n+len]=0;
    struct curl_slist *next=curl_slist_append(*headers,line);
    clear_header(line);
    if (!next) return 0;
    *headers=next;
    return 1;
}
#endif

uint64_t vm_auth_mail_upload(const uint8_t *uid,size_t ulen,const uint8_t *token,size_t tlen,
                             const uint8_t *body,size_t n,uint8_t *out,size_t cap) {
    if(!ulen || ulen>512 || !tlen || tlen>8192 || n<64 || n>8388608 || cap!=65536 ||
       memcmp(body,"--",2) || memcmp(body+62,"\r\n",2)) return 0;
    for(size_t i=2;i<62;i++) if(!body[i] || !strchr("0123456789abcdef",body[i])) return 0;
    for(size_t i=0;i<ulen;i++) if(uid[i]<33 || uid[i]>126) return 0;
    for(size_t i=0;i<tlen;i++) if(token[i]<33 || token[i]>126) return 0;
#ifdef VM_MOCK
    const char *dir=getenv("VULTIMAIL_MOCK_DIR");
    if (!dir || !*dir || ulen!=11 || memcmp(uid,"fixture-uid",11)) return 0;
    char path[4096];
    if(snprintf(path,sizeof(path),"%s/upload.json",dir)>=(int)sizeof(path)) return 0;
    FILE *file=fopen(path,"rb");
    if(!file) return 0;
    size_t size=fread(out,1,cap,file);
    int ok=feof(file) && !ferror(file);
    fclose(file);
    if(!ok) return 0;
    const char *capture=getenv("VM_MAIL_CAPTURE");
    if(capture && !strcmp(capture,"1")) {
        if(snprintf(path,sizeof(path),"%s/upload.request",dir)>=(int)sizeof(path)) return 0;
        file=fopen(path,"wbx");
        if(!file) return 0;
        size_t written=fwrite(body,1,n,file);
        if(fclose(file) || written!=n) return 0;
    }
    return size;
#else
    CURL *curl=curl_easy_init();
    if(!curl) return 0;
    struct curl_slist *headers=NULL;
    struct upload_reply buffer={out,0,cap};
    long status=0;
    size_t result=0;
    if(!add_upload_header(&headers,"Accept: application/vnd.protonmail.v1+json",NULL,0) ||
       !add_upload_header(&headers,"Content-Type: multipart/form-data; boundary=",body+2,60) ||
       !add_upload_header(&headers,"x-pm-appversion: Other",NULL,0) ||
       !add_upload_header(&headers,"x-pm-uid: ",uid,ulen) ||
       !add_upload_header(&headers,"Authorization: Bearer ",token,tlen)) goto done;
#define SET(k,v) do { if (curl_easy_setopt(curl,k,v)!=CURLE_OK) goto done; } while(0)
    SET(CURLOPT_URL,"https://mail.proton.me/api/mail/v4/attachments");
    SET(CURLOPT_HTTPHEADER,headers);
    SET(CURLOPT_PROXY,"");
    SET(CURLOPT_FOLLOWLOCATION,0L);
    SET(CURLOPT_NETRC,(long)CURL_NETRC_IGNORED);
    SET(CURLOPT_SSL_VERIFYHOST,2L);
    SET(CURLOPT_SSL_VERIFYPEER,1L);
    SET(CURLOPT_SSLVERSION,(long)CURL_SSLVERSION_TLSv1_2);
    SET(CURLOPT_NOSIGNAL,1L);
    SET(CURLOPT_CONNECTTIMEOUT,10L);
    SET(CURLOPT_TIMEOUT,30L);
    SET(CURLOPT_WRITEFUNCTION,upload_receive);
    SET(CURLOPT_WRITEDATA,&buffer);
    SET(CURLOPT_POSTFIELDSIZE,(long)n);
    SET(CURLOPT_POSTFIELDS,(const char*)body);
    if(curl_easy_perform(curl)==CURLE_OK && curl_easy_getinfo(curl,CURLINFO_RESPONSE_CODE,&status)==CURLE_OK &&
       status>=200 && status<300) result=buffer.used;
done:
    curl_easy_cleanup(curl);
    for(struct curl_slist *h=headers;h;h=h->next) clear_header(h->data);
    curl_slist_free_all(headers);
    return result;
#endif
}
