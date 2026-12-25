// Single-purpose multipart upload. The body and random boundary come from
// mime/multipart.Writer. No caller-controlled origins or redirect targets.
#include <stdint.h>
#include <string.h>
#include <stdlib.h>
#include <stdio.h>
uint64_t vm_auth_mail_upload(const uint8_t *uid,size_t ulen,const uint8_t *token,size_t tlen,
                             const uint8_t *body,size_t n,uint8_t *out,size_t cap) {
    if(!ulen || ulen>512 || !tlen || tlen>8192 || n<64 || n>8388608 || cap!=65536 ||
       memcmp(body,"--",2) || memcmp(body+62,"\r\n",2)) return 0;
    for(size_t i=2;i<62;i++) if(!body[i] || !strchr("0123456789abcdef",body[i])) return 0;
    for(size_t i=0;i<ulen;i++) if(uid[i]<33 || uid[i]>126) return 0;
    for(size_t i=0;i<tlen;i++) if(token[i]<33 || token[i]>126) return 0;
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
}

// Fixture builds never open a controlling terminal.
int32_t vm_auth_fixture_input(void) {return 1;}
uint64_t vm_auth_secret_line(uint64_t field,uint8_t *out,size_t cap) {
    (void)field; (void)out; (void)cap;
    return 0;
}
int32_t vm_auth_human(const uint8_t *url,size_t n,uint64_t expires) {
    const char *mode=getenv("VM_MOCK_HV");
    return mode && (!strcmp(mode,"confirm") || !strcmp(mode,"users") || !strcmp(mode,"salts")) && n==sizeof("https://verify.proton.me/?fixture")-1 &&
        !memcmp(url,"https://verify.proton.me/?fixture",n) && !expires;
}
