// Exercise the real terminal boundary with an isolated, synthetic controlling tty.
#ifdef __APPLE__
#include <util.h>
#else
#include <pty.h>
#endif
#include <sys/wait.h>
#include <unistd.h>
#include <string.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

extern int32_t vm_auth_human(const uint8_t *,size_t,uint64_t);
static const uint8_t url[]="https://verify.proton.me/?fixture";

static void check(const char *answer, int expected) {
    int fd, output[2];
    if(pipe(output)) exit(8);
    pid_t pid=forkpty(&fd,NULL,NULL,NULL);
    if(pid<0) exit(9);
    if(!pid) {
        close(output[0]);
        if(dup2(output[1],1)<0 || dup2(output[1],2)<0) _exit(7);
        alarm(5);
        _exit(vm_auth_human(url,sizeof(url)-1,0)==expected?0:1);
    }
    close(output[1]);
    char buf[1024]={0};
    size_t used=0;
    while(!strstr(buf,"else cancels.")) {
        ssize_t n=read(fd,buf+used,sizeof(buf)-used-1);
        if(n<=0) exit(2);
        used+=(size_t)n;
    }
    if(!strstr(buf,(const char *)url) || write(fd,answer,strlen(answer))!=(ssize_t)strlen(answer)) exit(3);
    while(read(fd,buf,sizeof(buf))>0) {}
    int status=0;
    if(waitpid(pid,&status,0)!=pid || status || read(output[0],buf,1)!=0) exit(4);
    close(fd);
    close(output[0]);
}

#include <termios.h>
extern uint64_t vm_auth_secret_line(uint64_t,uint8_t *,size_t);

static void check_secret(const char *input, const char *expected) {
    int fd;
    pid_t pid=forkpty(&fd,NULL,NULL,NULL);
    if(pid<0) exit(10);
    if(!pid) {
        alarm(5);
        struct termios before,after;
        if(tcgetattr(0,&before)) _exit(1);
        uint8_t data[64];
        size_t n=vm_auth_secret_line(0,data,sizeof(data));
        if(tcgetattr(0,&after) || before.c_lflag!=after.c_lflag) _exit(2);
        _exit(n==strlen(expected) && !memcmp(data,expected,n)?0:3);
    }
    char buf[1024]={0};
    size_t used=0;
    while(!strstr(buf,"Proton password: ")) {
        ssize_t n=read(fd,buf+used,sizeof(buf)-used-1);
        if(n<=0) exit(11);
        used+=(size_t)n;
    }
    if(write(fd,input,strlen(input))!=(ssize_t)strlen(input)) exit(12);
    ssize_t n;
    while((n=read(fd,buf,sizeof(buf)))>0) {
        for(ssize_t i=0;i<n;i++) if(buf[i]!='\n' && buf[i]!='\r') exit(13);
    }
    int status=0;
    if(waitpid(pid,&status,0)!=pid || status) exit(14);
    close(fd);
}

int main(void) {
    alarm(20);
    check_secret("fixture\xc3\xa9\x7f!\n","fixture!\n");
    check_secret("cancel\x03","");
    check("YES\n",1);
    check("no\n",0);
    check("YES!\n",0);
    if(vm_auth_human(url,sizeof(url)-1,1)!=-1) return 5;
    puts("Private terminal confirmation, cancellation, expiry and empty standard streams passed.");
}
