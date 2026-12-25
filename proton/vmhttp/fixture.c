// Test-only connector to a loopback HTTPS server. Never linked into services.
#include "exchange.h"
#include <arpa/inet.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "../transport/https.c"
#include "../authenticated/outgoing_http.c"
#include "../aliases/http.c"

static int port;
int fixture_connect(const char *host) {
    (void)host;
    struct sockaddr_in a={0};
    a.sin_family=AF_INET;
    a.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    a.sin_port=htons(port);
    int fd=socket(AF_INET,SOCK_STREAM,0);
    if(fd<0 || connect(fd,(struct sockaddr*)&a,sizeof(a)) || fcntl(fd,F_SETFL,O_NONBLOCK)) return -1;
    return fd;
}
#define B(s) (const uint8_t *)s,sizeof(s)-1
int main(int argc,char **argv) {
    if(argc!=2) return 2;
    port=atoi(argv[1]);
    uint8_t *buf=calloc(1,1048576);
    uint64_t meta[]={0,UINT64_MAX};
    if(vm_proton_https(B("uid"),B("fixture"),B("/mail/test"),NULL,0,NULL,0,buf,2,meta,2)!=5 ||
       meta[0]!=429 || meta[1]!=12 || vm_proton_finish(buf,5)!=5 || memcmp(buf,"a\0bcd",5)) return 3;
    for(int i=0;i<4;i++) {
        meta[0]=0;
        if(vm_proton_https(B("uid"),B("fixture"),B("/mail/reuse"),NULL,0,NULL,0,buf,64,meta,2)!=2 ||
           meta[0]!=200 || memcmp(buf,"ok",2)) return 13;
    }
    meta[0]=0;
    if(vm_proton_https(B("uid"),B("fixture"),B("/mail/compressed"),NULL,0,NULL,0,buf,16,meta,2)!=4096 ||
       vm_proton_finish(buf,4096)!=4096 || buf[0]!='z' || buf[4095]!='z') return 14;
    meta[0]=0;
    if(vm_proton_https(B("uid"),B("fixture"),B("/mail/test"),NULL,0,B("proof"),buf,64,meta,2)) return 10;
    if(vm_proton_https(NULL,0,NULL,0,B("/auth/v4"),B("{}"),B("bad\r\nheader"),buf,64,meta,2)) return 11;
    if(vm_proton_https(NULL,0,NULL,0,B("/auth/v4"),B("{}"),B("proof"),buf,64,meta,2)!=2 || meta[0]!=200) return 12;
    if(vm_alias_fetch(B("alias"),B("PATCH"),B("alias/5"),B("{}"),buf,1048576)!=2 || memcmp(buf,"{}",2)) return 4;
    const char body[]="--012345678901234567890123456789012345678901234567890123456789\r\nabc";
    if(vm_auth_mail_upload(B("uid"),B("fixture"),B(body),buf,65536)!=3 || memcmp(buf,"yes",3)) return 5;
    uint64_t res[3]={0};
    if(vm_exchange("wrong.invalid","/","GET","",NULL,0,buf,8,res,2,3)!=0) return 6;
    if(vm_exchange("mail.proton.me","/redirect","GET","",NULL,0,buf,8,res,2,3)!=0) return 7;
    if(vm_exchange("mail.proton.me","/large","GET","",NULL,0,buf,64,res,2,3)!=0) return 8;
    if(vm_exchange("mail.proton.me","/slow","GET","",NULL,0,buf,64,res,1,1)!=-1) return 9;
    free(buf);
    return 0;
}
