#include "exchange.h"
#include <stdio.h>
#include <string.h>

uint64_t vm_alias_fetch(const uint8_t *key,size_t n,const uint8_t *verb,size_t m,
                        const uint8_t *route,size_t len,const uint8_t *body,size_t b,
                        uint8_t *out,size_t cap) {
    char path[406]="/api/",method[8]={0},headers[4200];
    if(!n || n>4096 || !m || m>=sizeof(method) || !len || len>400 ||
       b>65536 || cap!=1048576 || memchr(verb,0,m)) return 0;
    for(size_t i=0;i<n;i++) if(key[i]<33 || key[i]>126) return 0;
    for(size_t i=0;i<len;i++) if(!route[i] ||
        !strchr("abcdefghijklmnopqrstuvwxyz0123456789/_?=",route[i])) return 0;
    memcpy(method,verb,m);
    memcpy(path+5,route,len);
    int size=snprintf(headers,sizeof(headers),"Authentication: %.*s\r\nContent-Type: application/json\r\n",(int)n,key);
    uint64_t meta[3]={0};
    int ok=size>0 && (size_t)size<sizeof(headers) &&
        vm_exchange("app.simplelogin.io",path,method,headers,body,b,out,cap,meta,12,12)==1;
    for(size_t i=0;i<sizeof(headers);i++) ((volatile char*)headers)[i]=0;
    if(!ok || meta[0]>=300) return 0;
    if(!meta[1]) {memcpy(out,"{}",2);return 2;}
    return meta[1];
}
