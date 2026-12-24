// Only the documented local stdio relay, one session per CLI process.
// Process lifecycle and bounded socket I/O only. Parsing and policy stay in Blood.
#include <sys/types.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#include <fcntl.h>
#include <signal.h>
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <poll.h>
#include <time.h>
#ifdef __APPLE__
#include <CommonCrypto/CommonDigest.h>
#else
#include <openssl/sha.h>
#endif

static int channel=-1;
static pid_t peer=-1;

int32_t vm_tool_close(void) {
    if (channel>=0) close(channel);
    channel=-1;
    if (peer>0) {
        kill(peer,SIGKILL);
        while(waitpid(peer,NULL,0)<0 && errno==EINTR) {}
    }
    peer=-1;return 1;
}
int32_t vm_tool_open(void) {
    int ends[2];
    if(channel>=0 || geteuid()==0 || getuid()!=geteuid()) return 0;
#ifdef VM_TOOL_FIXTURE
    const char *path=getenv("VULTIMAIL_TOOLS_RELAY");
    if(!path || strncmp(path,"/tmp/",5)!=0) return 0;
#else
    const char *path="/usr/local/bin/vultimail-mcp";
#endif
    if(socketpair(AF_UNIX,SOCK_STREAM,0,ends)) return 0;
    if(ends[0]<=2 || ends[1]<=2) {close(ends[0]);close(ends[1]);return 0;}
    peer=fork();
    if(!peer) {
        close(ends[0]);
        int dev=open("/dev/null",O_WRONLY);
        if(dev<0 || dup2(ends[1],0)<0 || dup2(ends[1],1)<0 || dup2(dev,2)<0) _exit(126);
        close(ends[1]);close(dev);
        char *const args[]={(char*)path,NULL};
        char *const env[]={NULL};
        execve(path,args,env);
        _exit(127);
    }
    close(ends[1]);
    if(peer<0){close(ends[0]);return 0;}
    channel=ends[0];
    if(fcntl(channel,F_SETFD,FD_CLOEXEC)<0 || fcntl(channel,F_SETFL,O_NONBLOCK)<0) {
        vm_tool_close();return 0;
    }
    return 1;
}

static int64_t now_ms(void) {
    struct timespec ts;
    if(clock_gettime(CLOCK_MONOTONIC,&ts)) return -1;
    return (int64_t)ts.tv_sec*1000+ts.tv_nsec/1000000;
}
static int64_t deadline;
static int ready(short events) {
    while(channel>=0) {
        int64_t now=now_ms();
        if(now<0 || now>=deadline) return 0;
        struct pollfd p={channel,events,0};
        int r=poll(&p,1,(int)(deadline-now));
        if(r<0 && errno==EINTR)continue;
        return r>0 && (p.revents&events);
    }
    return 0;
}
int32_t vm_tool_write(const uint8_t *raw,size_t size) {
    deadline=now_ms()+235000;
    while(size && ready(POLLOUT)) {
        ssize_t n=send(channel,raw,size,MSG_NOSIGNAL);
        if(n<0 && (errno==EAGAIN || errno==EINTR))continue;
        if(n<=0)return 0;
        raw+=n;size-=(size_t)n;
    }
    return !size;
}
uint64_t vm_tool_read(uint8_t *out,size_t capacity) {
    while(ready(POLLIN)) {
        ssize_t n=recv(channel,out,capacity,0);
        if(n<0 && (errno==EAGAIN || errno==EINTR))continue;
        return n>0?(uint64_t)n:0;
    }
    return 0;
}
int32_t vm_tool_pause(uint64_t seconds) {
#ifndef VM_TOOL_FIXTURE
    while(seconds && seconds<=300) seconds=sleep((unsigned int)seconds);
#else
    (void)seconds;
#endif
    return 1;
}
// RFC 4122 UUIDv5 for legacy import identifiers.
int32_t vm_tool_uid(const uint8_t *name,size_t size,uint8_t *out,size_t capacity) {
    uint8_t bytes[144]={0x6b,0xa7,0xb8,0x11,0x9d,0xad,0x11,0xd1,0x80,0xb4,0x00,0xc0,0x4f,0xd4,0x30,0xc8};
    if(size>128 || capacity<20)return 0;
    memcpy(bytes+16,name,size);
#ifdef __APPLE__
    return CC_SHA1(bytes,(CC_LONG)(16+size),out)!=NULL;
#else
    return SHA1(bytes,16+size,out)!=NULL;
#endif
}
