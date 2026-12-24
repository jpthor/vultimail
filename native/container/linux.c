// Linux primitives not exposed by Blood's standard library.
// The parent never reads client payloads. No libc functions run on their data.
#define _GNU_SOURCE
#include <stdint.h>
#include <stddef.h>
#ifdef __linux__
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <pwd.h>
#include <signal.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <unistd.h>

static volatile sig_atomic_t stopping;
static void stop(int sig) { (void)sig; stopping=1; }
static uid_t worker;
static gid_t group;

int32_t vm_init(void) {
    const struct rlimit zero = {0,0};
    struct sigaction act = {.sa_handler = stop};
    sigemptyset(&act.sa_mask);
    umask(077);
    for (int i=0;i<3;++i) if (fcntl(i,F_GETFD)<0) return 0;
    if (getuid()!=geteuid() || getgid()!=getegid() ||
        setrlimit(RLIMIT_CORE,&zero) || prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0) ||
        sigaction(SIGINT,&act,NULL) || sigaction(SIGTERM,&act,NULL) ||
        sigaction(SIGHUP,&act,NULL) || signal(SIGCHLD,SIG_DFL)==SIG_ERR ||
        sigprocmask(SIG_SETMASK,&act.sa_mask,NULL)) return 0;
    return 1;
}

uint32_t vm_worker_uid(void) {
    struct passwd *p=getpwnam("vultimail-native-worker");
    if (!p || !p->pw_uid || !p->pw_gid) return 0;
    worker=p->pw_uid;
    group=p->pw_gid;
    struct group *g=getgrnam("vultimail-native-worker");
    if (!g || g->gr_gid!=group) return 0;
    return worker;
}

// A sealed, read-only snapshot has no pathname and disappears on last close.
// Pass it as fd 3 only to the dedicated worker. Never touch the owner's key.
static int snapshot=-1;
int32_t vm_snapshot(const uint8_t *data,size_t n) {
    if (!worker || !n || n>65536 || snapshot!=-1) return 0;
    snapshot=memfd_create("worker-policy",MFD_CLOEXEC|MFD_ALLOW_SEALING);
    return snapshot>=3 && write(snapshot,data,n)==(ssize_t)n &&
           lseek(snapshot,0,SEEK_SET)==0 && !fchmod(snapshot,0400) && !fchown(snapshot,worker,group) &&
           !fcntl(snapshot,F_ADD_SEALS,F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL);
}
int32_t vm_allow_clients(void) {
    struct group *g=getgrnam("vultimail-clients");
    return g && g->gr_gid && g->gr_gid!=group &&
           !lchown("/run/vultimail.sock",0,g->gr_gid) && !chmod("/run/vultimail.sock",0660);
}
int32_t vm_stopping(void) { return stopping; }

// Match the MCP worker's systemd AF_UNIX restriction. The SimpleLogin
// process intentionally retains HTTPS access and runs as the login owner.
static int local_only(void) {
#if defined(__aarch64__)
#define HOST_ARCH AUDIT_ARCH_AARCH64
#elif defined(__x86_64__)
#define HOST_ARCH AUDIT_ARCH_X86_64
#else
#error unsupported architecture
#endif
    struct sock_filter code[]={
        BPF_STMT(BPF_LD|BPF_W|BPF_ABS,offsetof(struct seccomp_data,arch)),
        BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,HOST_ARCH,1,0),
        BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_KILL_PROCESS),
        BPF_STMT(BPF_LD|BPF_W|BPF_ABS,offsetof(struct seccomp_data,nr)),
        BPF_JUMP(BPF_JMP|BPF_JGE|BPF_K,0x40000000,4,0),
        BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,SYS_io_uring_setup,3,0),
        BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,SYS_socket,0,3),
        BPF_STMT(BPF_LD|BPF_W|BPF_ABS,offsetof(struct seccomp_data,args[0])),
        BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,AF_UNIX,1,0),
        BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ERRNO|EPERM),
        BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ALLOW)
    };
    struct sock_fprog program={sizeof(code)/sizeof(*code),code};
    return prctl(PR_SET_SECCOMP,SECCOMP_MODE_FILTER,&program,0,0);
}

int32_t vm_spawn(int32_t fd,const uint8_t *dir,size_t n) {
    char env[4096]="CREDENTIALS_DIRECTORY=";
    const size_t prefix=sizeof("CREDENTIALS_DIRECTORY=")-1;
    int mcp=snapshot>=3;
    if (fd<3 || fd==snapshot || !n || n>=sizeof(env)-prefix ||
        (mcp ? geteuid()!=0 : geteuid()==0)) return -1;
    for (size_t i=0;i<n;++i) env[prefix+i]=dir[i];
    char *envp[]={env,"PATH=/usr/bin:/bin","LANG=C",NULL};
    char *argv[]={mcp ? "/opt/vultimail-native/libexec/vultimail-blood" :
                         "/opt/vultimail-native/libexec/vultimail-aliases",NULL};
    pid_t parent=getpid(), pid=fork();
    if (pid) return pid;
    // After fork only use syscall-like operations before exec. No user
    // commands, dynamic search paths, inherited environments or debug logs.
    if (fcntl(fd,F_SETFL,0)<0 || dup2(fd,0)<0 || dup2(fd,1)<0 || chdir("/")) _exit(125);
    int sink=open("/dev/null",O_WRONLY);
    if (sink<0 || dup2(sink,2)<0) _exit(125);
    if (mcp && (dup2(snapshot,3)<0 || fcntl(3,F_SETFD,0)<0 ||
        setgroups(0,NULL) || setresgid(group,group,group) || setresuid(worker,worker,worker) ||
        getuid()!=worker || getgid()!=group || local_only())) _exit(125);
    if (syscall(SYS_close_range,mcp?4:3,~0U,0) ||
        prctl(PR_SET_PDEATHSIG,SIGKILL,0,0,0) || getppid()!=parent) _exit(125);
    if (mcp && open("/proc/self/fd/3",O_RDONLY|O_CLOEXEC)<0) _exit(125);
    if (!mcp) alarm(44);
    execve(argv[0],argv,envp);
    _exit(126);
}
int32_t vm_wait(int32_t pid,int32_t block) {
    if (pid<=0) return -1;
    int status;
    pid_t r;
    do { r=waitpid(pid,&status,block?0:WNOHANG); } while (r<0 && errno==EINTR);
    if (r<0) return -1;
    if (!r) return 0;
    return WIFEXITED(status) && WEXITSTATUS(status)>=125 ? -1 : 1;
}
void vm_stop(int32_t pid) { if (pid>0) kill(pid,SIGKILL); }
#else
// Allow model checking on development hosts without a Linux runtime.
int32_t vm_init(void) { return 0; }
uint32_t vm_worker_uid(void) { return 0; }
int32_t vm_snapshot(const uint8_t *d,size_t n) { return 0; }
int32_t vm_allow_clients(void) { return 0; }
int32_t vm_stopping(void) { return 1; }
int32_t vm_spawn(int32_t fd,const uint8_t *d,size_t n) { return -1; }
int32_t vm_wait(int32_t pid,int32_t block) { return -1; }
void vm_stop(int32_t pid) { }
#endif
