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

static int private_mode(int fd, mode_t mode) {
    struct stat s;
    return fd >= 0 && fstat(fd, &s) == 0 && s.st_uid == geteuid() && geteuid() != 0 &&
        getuid() == geteuid() && (s.st_mode & 07777) == mode &&
        (mode == 0700 ? S_ISDIR(s.st_mode) : S_ISREG(s.st_mode) && s.st_nlink == 1);
}

uint64_t vm_auth_profile_read(const uint8_t *path, size_t len, uint8_t *out, size_t cap) {
    char file[4096];
    if (!len || path[0]!='/' || len>=sizeof(file) || memchr(path, 0, len)) return 0;
    memcpy(file,path,len);
    file[len]=0;
    int fd=open(file,O_RDONLY|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC);
    if (fd<0) return 0;
    size_t used=0;
    if (private_mode(fd,0600)) {
        while (used<cap) {
            ssize_t n=read(fd,out+used,cap-used);
            if (n<0 && errno==EINTR) continue;
            if (n<=0) {
                if (n<0) used=0;
                break;
            }
            used+=(size_t)n;
        }
    }
    close(fd);
    return used<cap ? used : 0;
}

static int exclusive(int dir,const char *name,const uint8_t *data,size_t len) {
    int fd=openat(dir,name,O_WRONLY|O_CREAT|O_EXCL|O_CLOEXEC|O_NOFOLLOW,0600);
    if(fd<0) return 0;
    int ok=private_mode(fd,0600) && write(fd,data,len)==(ssize_t)len && fsync(fd)==0;
    if(close(fd)!=0) ok=0;
    if(!ok) unlinkat(dir,name,0);
    return ok;
}

int32_t vm_auth_profile_save(const uint8_t *policy,size_t n,const uint8_t *worker,size_t m) {
    const char *path=getenv("VULTIMAIL_AUTH_DIR");
    if (!path || *path!='/' || !n || n>=65536 || m>=65536) return 0;
    int fd=open(path,O_DIRECTORY|O_RDONLY|O_NOFOLLOW|O_CLOEXEC);
    if(fd<0) return 0;
    DIR *dir=fdopendir(fd);
    if (!dir) { close(fd); return 0; }
    int ok=0;
    if (private_mode(fd,0700)) {
        errno=0;
        struct dirent *e;
        while ((e=readdir(dir))) {
            if (strcmp(e->d_name,".") && strcmp(e->d_name,"..")) break;
        }
        // Publish the worker file first. Policy presence allows owner startup.
        if (!e && !errno && (!m || exclusive(fd,"worker.json",worker,m))) {
            if (exclusive(fd,"policy.json",policy,n)) ok=fsync(fd)==0;
            else if (m) unlinkat(fd,"worker.json",0);
        }
    }
    closedir(dir);
    return ok;
}

int32_t vm_auth_enrollment_private(void) {
    struct rlimit no_core={0,0};
    return getuid()==geteuid() && geteuid()!=0 && setrlimit(RLIMIT_CORE,&no_core)==0;
}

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

// The vault holds its account lock here. Check metadata only and keep the
// prior encrypted record in place until the completed login commits.
int32_t vm_auth_prior_record(const uint8_t *fp,size_t len) {
    const char *path=getenv("VULTIMAIL_AUTH_DIR");
    if(!path || *path!='/' || (len!=40 && len!=64)) return -1;
    for(size_t i=0;i<len;i++) if(!fp[i] || !strchr("0123456789abcdefABCDEF",fp[i])) return -1;
    char name[96]="protonlite-session.";
    size_t prefix=strlen(name);
    memcpy(name+prefix,fp,len);
    memcpy(name+prefix+len,".gpg",5);
    int fd=open(path,O_DIRECTORY|O_RDONLY|O_NOFOLLOW|O_CLOEXEC);
    if(fd<0) return -1;
    struct stat st;
    int result=-1;
    if(private_mode(fd,0700)) {
        if(fstatat(fd,name,&st,AT_SYMLINK_NOFOLLOW)<0) {
            if(errno==ENOENT) result=0;
        } else if(S_ISREG(st.st_mode) && st.st_nlink==1 && st.st_uid==geteuid() &&
                  (st.st_mode&07777)==0600) result=1;
    }
    close(fd);
    return result;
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
