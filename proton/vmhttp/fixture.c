// Test-only connector to a loopback HTTPS server. Never linked into services.
#include "vmhttp.h"
#include <stdlib.h>
#include <string.h>

static int port;
uint16_t fixture_port(void) { return (uint16_t)port; }
#define B(s) (const uint8_t *)s,sizeof(s)-1
static uint64_t state[8];
#define PERFORM(...) vm_proton_https(__VA_ARGS__,state,8)
#define FINISH(buf,n) vm_proton_finish(buf,n,state,8)
int main(int argc,char **argv) {
    if(argc!=2) return 2;
    port=atoi(argv[1]);
    uint8_t *buf=calloc(1,1048576);
    uint64_t meta[]={0,UINT64_MAX};
    if(PERFORM(B("uid"),B("fixture"),B("/mail/test"),NULL,0,NULL,0,buf,2,meta,2)!=5 ||
       meta[0]!=429 || meta[1]!=12 || FINISH(buf,5)!=5 || memcmp(buf,"a\0bcd",5)) return 3;
    // A tiny gzip body is larger on the wire than after decoding.
    memset(buf,0,5); meta[0]=0;
    if(PERFORM(B("uid"),B("fixture"),B("/mail/test"),NULL,0,NULL,0,buf,5,meta,2)!=5 ||
       meta[0]!=429 || memcmp(buf,"a\0bcd",5) || FINISH(buf,5)!=0) return 19;
    for(int i=0;i<6;i++) {
        meta[0]=0;
        if(PERFORM(B("uid"),B("fixture"),B("/mail/mixed"),NULL,0,NULL,0,buf,64,meta,2)!=2 ||
           meta[0]!=200 || memcmp(buf,"ok",2)) return 20;
    }
    for(int i=0;i<4;i++) {
        meta[0]=0;
        if(PERFORM(B("uid"),B("fixture"),B("/mail/reuse"),NULL,0,NULL,0,buf,64,meta,2)!=2 ||
           meta[0]!=200 || memcmp(buf,"ok",2)) return 13;
    }
    meta[0]=0;
    if(PERFORM(B("uid"),B("fixture"),B("/mail/compressed"),NULL,0,NULL,0,buf,16,meta,2)!=4096 ||
       FINISH(buf,4096)!=4096 || buf[0]!='z' || buf[4095]!='z') return 14;
    meta[0]=0;
    if(PERFORM(B("uid"),B("fixture"),B("/mail/test"),NULL,0,B("proof"),buf,64,meta,2)) return 10;
    if(PERFORM(NULL,0,NULL,0,B("/auth/v4"),B("{}"),B("bad\r\nheader"),buf,64,meta,2)) return 11;
    if(PERFORM(NULL,0,NULL,0,B("/auth/v4"),B("{}"),B("proof"),buf,64,meta,2)!=2 || meta[0]!=200) return 12;
    if(vm_alias_fetch(B("alias"),B("PATCH"),B("alias/5"),B("{}"),buf,1048576)!=2 || memcmp(buf,"{}",2)) return 4;
    const char body[]="--012345678901234567890123456789012345678901234567890123456789\r\nabc";
    if(vm_auth_mail_upload(B("uid"),B("fixture"),B(body),buf,65536)!=3 || memcmp(buf,"yes",3)) return 5;
    if(vm_proton_invite(B("https://family.example.invalid:8443"),B("signed-proof"),buf,65)!=11 || memcmp(buf,"family-test",11)) return 15;
    uint64_t res[3]={0};
    const uint8_t block[]={0,1,2,255,0};
    uint64_t status[3]={0};
    if(vm_proton_drive(NULL,0,B("block"),B("POST"),B("https://storage.proton.me/object?x=1"),
       block,sizeof(block),buf,2,status,3,state,8)!=1 || status[0]!=200 || status[1]!=sizeof(block) ||
       FINISH(buf,5)!=5 || memcmp(buf,block,5) || FINISH(buf,5)!=0) return 16;
    if(vm_proton_drive(NULL,0,B("block"),B("GET"),B("https://storage.proton.me/object?x=1"),
       NULL,0,buf,64,status,3,state,8)!=1 || status[0]!=200 || status[1]!=sizeof(block) || memcmp(buf,block,5)) return 17;
    if(vm_proton_drive(B("uid"),B("owner"),B("DELETE"),B("/drive/v2/shares/S/members/M"),
       NULL,0,buf,64,status,3,state,8)!=1 || status[0]!=200 || status[1]!=sizeof(block) || memcmp(buf,block,5)) return 18;
    if(vmhttp_exchange(B("wrong.invalid"),B("/"),B("GET"),NULL,0,NULL,0,buf,8,res,3,2,3)!=0) return 6;
    if(vmhttp_exchange(B("mail.proton.me"),B("/redirect"),B("GET"),NULL,0,NULL,0,buf,8,res,3,2,3)!=0) return 7;
    if(vmhttp_exchange(B("mail.proton.me"),B("/large"),B("GET"),NULL,0,NULL,0,buf,64,res,3,2,3)!=0) return 8;
    if(vmhttp_exchange(B("mail.proton.me"),B("/slow"),B("GET"),NULL,0,NULL,0,buf,64,res,3,1,1)!=-1) return 9;
    vm_proton_drop(state,8);
    free(buf);
    return 0;
}
