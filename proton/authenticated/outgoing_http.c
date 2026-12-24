// Single-purpose multipart upload. The body and random boundary come from
// mime/multipart.Writer. No caller-controlled origins or redirect targets.
#include <stdint.h>
#include <string.h>
#include <stdlib.h>
#include <stdio.h>

#ifndef VM_MOCK
#include "exchange.h"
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
    char headers[9216];
    int len=snprintf(headers,sizeof(headers),
      "Accept: application/vnd.protonmail.v1+json\r\nContent-Type: multipart/form-data; boundary=%.60s\r\n"
      "x-pm-appversion: Other\r\nx-pm-uid: %.*s\r\nAuthorization: Bearer %.*s\r\n",
      body+2,(int)ulen,uid,(int)tlen,token);
    uint64_t meta[3]={0};
    int ok=len>0 && (size_t)len<sizeof(headers) &&
        vm_exchange("mail.proton.me","/api/mail/v4/attachments","POST",headers,body,n,out,cap,meta,10,30)==1;
    for(size_t i=0;i<sizeof(headers);++i) ((volatile char*)headers)[i]=0;
    return ok && meta[0]<300?meta[1]:0;
#endif
}
