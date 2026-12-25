// POSIX boundary for the private enrollment CLI. No secrets in argv or logs.
#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <termios.h>
#include <time.h>
#include <sys/select.h>
#include <unistd.h>

// Require a foreground controlling terminal, never redirected stdio.
// Disable signal characters for this one line so Ctrl-C can restore echo.
uint64_t vm_auth_secret_line(uint64_t field, uint8_t *out, size_t cap) {
#ifdef VM_MOCK
    (void)field; (void)out; (void)cap;
    return 0;
#else
    const char *prompts[]={"Proton password: ","Mailbox password (blank for one-password mode): ","Authenticator code: "};
    if (field>=3 || !cap) return 0;
    int fd=open("/dev/tty",O_RDWR|O_CLOEXEC);
    if (fd<0) return 0;
    struct termios orig;
    size_t n=0;
    if (tcgetpgrp(fd)!=getpgrp() || tcgetattr(fd,&orig)) goto end;
    struct termios t=orig;
    t.c_lflag &= ~(ECHO|ECHONL|ISIG|ICANON|IEXTEN);
    t.c_cc[VMIN]=1;
    t.c_cc[VTIME]=0;
    if(tcsetattr(fd,TCSAFLUSH,&t)) goto end;
    size_t len=strlen(prompts[field]);
    if(write(fd,prompts[field],len)!=(ssize_t)len) goto restore;
    while (n<cap) {
        uint8_t c;
        if(read(fd,&c,1)!=1) { n=0; break; }
        if(c=='\n' || c=='\r') { out[n++]='\n'; goto restore; }
        if(c==127 || c==8) {
            if(n) { do { n--; } while(n && (out[n]&0xc0)==0x80); }
        } else if(c<32) { n=0; break; }
        else out[n++]=c;
    }
    n=0;
restore:
    if(tcsetattr(fd,TCSAFLUSH,&orig)) n=0;
    (void)write(fd,"\n",1);
end:
    close(fd);
    return n;
#endif
}

int32_t vm_auth_fixture_input(void) {
#ifdef VM_MOCK
    return 1;
#else
    return 0;
#endif
}

/* Only a foreground owner can acknowledge a Proton challenge. Never put
 * the URL on a standard stream, in argv, an environment variable or a file. */
int32_t vm_auth_human(const uint8_t *url,size_t n,uint64_t expires) {
#ifdef VM_MOCK
    const char *mode=getenv("VM_MOCK_HV");
    return mode && (!strcmp(mode,"confirm") || !strcmp(mode,"users") || !strcmp(mode,"salts")) && n==sizeof("https://verify.proton.me/?fixture")-1 &&
        !memcmp(url,"https://verify.proton.me/?fixture",n) && !expires;
#else
    static const char host[]="https://verify.proton.me";
    const size_t m=sizeof(host)-1;
    if(!geteuid() || getuid()!=geteuid() || n<=m || n>8192 || memcmp(url,host,m) ||
       (url[m]!='/' && url[m]!='?' && url[m]!='#')) return 0;
    for(size_t i=0;i<n;i++) if(url[i]<33 || url[i]>126 || url[i]=='\\') return 0;
    time_t now=time(NULL);
    if(now<0 || (expires && expires<=(uint64_t)now)) return -1;
    uint64_t limit=600;
    if(expires && expires-(uint64_t)now<limit) limit=expires-(uint64_t)now;
    int fd=open("/dev/tty",O_RDWR|O_CLOEXEC|O_NOCTTY);
    if(fd<0) return 0;
    int result=0;
    struct termios t;
    if(tcgetpgrp(fd)!=getpgrp() || tcgetattr(fd,&t) || !(t.c_lflag&ICANON) ||
       tcflush(fd,TCIFLUSH)) goto done;
    const char start[]="Proton requires human verification. Open this link privately. Never share it.\n";
    const char end[]="\nAfter completing verification, type YES and press Enter. Anything else cancels.\n";
    if(write(fd,start,sizeof(start)-1)!=(ssize_t)sizeof(start)-1 ||
       write(fd,url,n)!=(ssize_t)n || write(fd,end,sizeof(end)-1)!=(ssize_t)sizeof(end)-1) goto done;
    if(fd>=FD_SETSIZE) goto done;
    fd_set input;
    FD_ZERO(&input);
    FD_SET(fd,&input);
    struct timeval timeout={.tv_sec=(time_t)limit};
    int r=select(fd+1,&input,NULL,NULL,&timeout);
    if(!r) result=-1;
    if(r!=1 || !FD_ISSET(fd,&input) || tcgetpgrp(fd)!=getpgrp()) goto done;
    char answer[8];
    if(read(fd,answer,sizeof(answer))!=4 || memcmp(answer,"YES\n",4)) goto done;
    time_t after=time(NULL);
    result=after>=now && (uint64_t)(after-now)<limit ? 1 : -1;
done:
    close(fd);
    return result;
#endif
}
