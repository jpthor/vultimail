// Routes are selected by the Blood owner. Credentials never enter a URL.
#include "exchange.h"
#include "response.h"
#include <stdio.h>

static int printable(const uint8_t *s,size_t n) {
    for(size_t i=0;i<n;i++) if(s[i]<=32 || s[i]>=127) return 0;
    return 1;
}
uint64_t vm_proton_https(const uint8_t *uid,size_t uid_len,const uint8_t *token,size_t token_len,
                         const uint8_t *route,size_t len,const uint8_t *body,size_t body_len,
                         const uint8_t *hv,size_t hv_len,uint8_t *out,size_t capacity,uint64_t *meta,size_t slots) {
    vm_proton_finish(NULL,0);
    if(slots!=2 || !len || len>2048 || route[0]!='/' || body_len>VM_MAX_BODY ||
       uid_len>512 || token_len>8192 || capacity>VM_MAX_BODY || !printable(uid,uid_len) ||
       !printable(token,token_len) || !printable(route,len) || memchr(route,'\\',len) || memchr(route,'#',len)) return 0;
    char path[2053]="/api",headers[18432];
    memcpy(path+4,route,len);
    const char *verb=body_len?"POST":"GET";
    if(meta[0]) {
        if(!uid_len || !token_len || meta[0]>3) return 0;
        verb=meta[0]==1?"POST":meta[0]==2?"PUT":"DELETE";
    } else if(!body_len && !strcmp(path,"/api/auth/v4")) {
        if(!uid_len || !token_len) return 0;
        verb="DELETE";
    } else if(body_len && (!strncmp(path,"/api/mail/",10) ||
             !strncmp(path,"/api/contacts/v4/contacts/",sizeof("/api/contacts/v4/contacts/")-1))) {
        if(!uid_len || !token_len) return 0;
        verb="PUT";
    }
    if(hv_len) {
        int auth=!strcmp(path,"/api/auth/v4") && !uid_len && !token_len && body_len;
        int lookup=(!strcmp(path,"/api/core/v4/users") || !strcmp(path,"/api/core/v4/keys/salts"))
                   && uid_len && token_len && !body_len;
        if(meta[0] || (!auth && !lookup) || hv_len>8192 || !printable(hv,hv_len)) return 0;
    }
    int n=snprintf(headers,sizeof(headers),
        "Accept: application/vnd.protonmail.v1+json\r\nContent-Type: application/json\r\n"
        "x-pm-appversion: Other\r\nUser-Agent: VultiMail/0.1\r\n%s%.*s%s%s%.*s%s",
        uid_len?"x-pm-uid: ":"",(int)uid_len,uid_len?(const char*)uid:"",uid_len?"\r\n":"",
        token_len?"Authorization: Bearer ":"",(int)token_len,token_len?(const char*)token:"",token_len?"\r\n":"");
    if(hv_len && n>0 && (size_t)n<sizeof(headers)) {
        int more=snprintf(headers+n,sizeof(headers)-(size_t)n,
            "x-pm-human-verification-token: %.*s\r\nx-pm-human-verification-token-type: captcha\r\n",
            (int)hv_len,(const char*)hv);
        n=more>0?n+more:-1;
    }
    uint8_t *data=malloc(VM_MAX_BODY);
    uint64_t result[3]={0};
    int rc=0;
    if(data && n>0 && (size_t)n<sizeof(headers))
        rc=vm_exchange("mail.proton.me",path,verb,headers,body,body_len,data,VM_MAX_BODY,result,10,30);
    erase(headers,sizeof(headers));
    if(rc<0) meta[1]=UINT64_MAX-2;
    if(rc==1) {
        meta[0]=result[0];
        if(result[2]) meta[1]=result[2];
        if(result[0]==200 && !strncmp(path,"/api/mail/v4/attachments/",sizeof("/api/mail/v4/attachments/")-1))
            meta[1]=UINT64_MAX-1;
        if(result[1]>capacity) {
            pending=data;
            pending_size=result[1];
            return pending_size;
        }
        struct sink sink={out,0,capacity};
        if(result[1]) receive((char*)data,1,result[1],&sink);
    }
    if(data) {erase(data,result[1]);free(data);}
    return rc==1?result[1]:0;
}
