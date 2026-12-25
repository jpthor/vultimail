// Socket and TLS boundary. Blood formats the request and decodes the response.
// No URL dispatch, credentials from the environment, proxy or redirect logic.
#include "exchange.h"
#include "vmhttp.h"
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <openssl/ssl.h>
#include <openssl/err.h>
#include <openssl/x509v3.h>

static int64_t millis(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC,&t);
    return t.tv_sec*1000LL+t.tv_nsec/1000000;
}
static int ready(int fd,short events,int64_t until) {
    for (;;) {
        struct pollfd p={fd,events,0};
        int64_t left=until-millis();
        if(left<=0) return 0;
        int rc=poll(&p,1,(int)left);
        if(rc<0 && errno==EINTR) continue;
        return rc>0 && (p.revents & events);
    }
}

// The resolver owns its inputs if the caller reaches its deadline first.
struct lookup {
    pthread_mutex_t mu;
    pthread_cond_t done;
    char host[256];
    struct addrinfo *addresses;
    int finished,abandoned;
};
static void drop_lookup(struct lookup *q) {
    pthread_cond_destroy(&q->done);
    pthread_mutex_destroy(&q->mu);
    free(q);
}
static void *resolve(void *arg) {
    struct lookup *q=arg;
    struct addrinfo hints={0},*a=NULL;
    hints.ai_socktype=SOCK_STREAM;
    hints.ai_family=AF_UNSPEC;
    if(getaddrinfo(q->host,"443",&hints,&a)!=0) a=NULL;
    pthread_mutex_lock(&q->mu);
    if(q->abandoned) {
        pthread_mutex_unlock(&q->mu);
        if(a) freeaddrinfo(a);
        drop_lookup(q);
    } else {
        q->addresses=a;
        q->finished=1;
        pthread_cond_signal(&q->done);
        pthread_mutex_unlock(&q->mu);
    }
    return NULL;
}
static int dial(const char *host,int64_t until) {
#ifdef VM_TLS_TEST
    extern int fixture_connect(const char *);
    (void)until;
    return fixture_connect(host);
#else
    struct lookup *q=calloc(1,sizeof(*q));
    if(!q) return -1;
    strcpy(q->host,host);
    if(pthread_mutex_init(&q->mu,NULL)) { free(q); return -1; }
    if(pthread_cond_init(&q->done,NULL)) { pthread_mutex_destroy(&q->mu); free(q); return -1; }
    pthread_t worker;
    if(pthread_create(&worker,NULL,resolve,q)) { drop_lookup(q); return -1; }
    pthread_detach(worker);
    pthread_mutex_lock(&q->mu);
    while(!q->finished) {
        int64_t left=until-millis();
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME,&ts);
        ts.tv_nsec+=(left%1000)*1000000;
        ts.tv_sec+=left/1000+ts.tv_nsec/1000000000;
        ts.tv_nsec%=1000000000;
        if(left<=0 || pthread_cond_timedwait(&q->done,&q->mu,&ts)!=0) {
            if(q->finished) break;
            q->abandoned=1;
            pthread_mutex_unlock(&q->mu);
            return -1;
        }
    }
    struct addrinfo *addresses=q->addresses;
    pthread_mutex_unlock(&q->mu);
    drop_lookup(q);
    int fd=-1;
    for(struct addrinfo *a=addresses;a && millis()<until;a=a->ai_next) {
        fd=socket(a->ai_family,SOCK_STREAM,0);
        if(fd<0) continue;
        int err=0;
        socklen_t len=sizeof(err);
        int64_t attempt=a->ai_next ? millis()+(until-millis())/2 : until;
        if(fcntl(fd,F_SETFD,FD_CLOEXEC)==0 && fcntl(fd,F_SETFL,O_NONBLOCK)==0 &&
           (connect(fd,a->ai_addr,a->ai_addrlen)==0 ||
            (errno==EINPROGRESS && ready(fd,POLLOUT,attempt) &&
             getsockopt(fd,SOL_SOCKET,SO_ERROR,&err,&len)==0 && !err))) break;
        close(fd);
        fd=-1;
    }
    if(addresses) freeaddrinfo(addresses);
    return fd;
#endif
}
static int again(SSL *ssl,int err,int64_t until) {
    if(err!=SSL_ERROR_WANT_READ && err!=SSL_ERROR_WANT_WRITE) return 0;
    return ready(SSL_get_fd(ssl),err==SSL_ERROR_WANT_READ?POLLIN:POLLOUT,until);
}
static int send_bytes(SSL *ssl,const uint8_t *data,size_t n,int64_t until) {
    while(n && millis()<until) {
        ERR_clear_error();
        int rc=SSL_write(ssl,data,(int)n);
        if(rc>0) {data+=rc; n-=(size_t)rc;}
        else if(!again(ssl,SSL_get_error(ssl,rc),until)) return 0;
    }
    return n==0;
}
// Only bodyless reads on the fixed Proton API origin can borrow this
// socket. One idle connection per process, never shared while in use.
// No credentials or response bytes are cached here. Never retry writes.
struct idle_read { SSL *ssl; int64_t born, idle; pid_t pid; };
static pthread_mutex_t idle_lock=PTHREAD_MUTEX_INITIALIZER;
static struct idle_read idle;

static void discard_read(SSL *ssl) {
    if(!ssl) return;
    int fd=SSL_get_fd(ssl);
    SSL_free(ssl);
    if(fd>=0) close(fd);
}
static SSL *take_read(int64_t now,int64_t *born) {
    pthread_mutex_lock(&idle_lock);
    struct idle_read slot=idle;
    idle.ssl=NULL;
    pthread_mutex_unlock(&idle_lock);
    if(!slot.ssl) return NULL;
    struct pollfd p={SSL_get_fd(slot.ssl),POLLIN,0};
    if(slot.pid!=getpid() || now-slot.idle>=10000 || now-slot.born>=60000 ||
       SSL_has_pending(slot.ssl) || SSL_get_shutdown(slot.ssl) || poll(&p,1,0)!=0) {
        discard_read(slot.ssl);
        return NULL;
    }
    *born=slot.born;
    return slot.ssl;
}
static void save_read(SSL *ssl,int64_t born) {
    pthread_mutex_lock(&idle_lock);
    SSL *prior=idle.ssl;
    idle=(struct idle_read){ssl,born,millis(),getpid()};
    pthread_mutex_unlock(&idle_lock);
    discard_read(prior);
}

void vm_exchange_free(uint8_t *out,size_t n) {
    if(out) {OPENSSL_cleanse(out,n);free(out);}
}

// Size the common path by the received bytes. Compressed responses may
// expand past that size. Retry only the local decode, never the request.
static int decode_reply(uint8_t *wire,size_t used,int closed,uint8_t *out,
                        uint8_t **owned,size_t cap,uint64_t meta[3]) {
    time_t now=time(NULL);
    if(!owned) return vmhttp_reply(wire,used,closed,now,out,cap,meta,3);
    size_t size=used<cap?used:cap;
    for(;;) {
        out=malloc(size);
        if(!out) return 0;
        if(vmhttp_reply(wire,used,closed,now,out,size,meta,3)) {
            *owned=out;
            return 1;
        }
        free(out); // Blood copies into out only after validating the whole response.
        if(size==cap) return 0;
        size=cap;
    }
}

static int exchange_impl(const char *host,const char *path,const char *verb,const char *lines,
                const uint8_t *body,size_t n,uint8_t *out,uint8_t **owned,size_t cap,uint64_t meta[3],
                int connect_seconds,int total_seconds) {
    if(!*host || strlen(host)>253 || n>8388608 || cap>8388608 || !cap) return 0;
    if(vmhttp_thread_enter()!=0) return 0;
    int64_t start=millis(),until=start+1000*connect_seconds;
    int fd=-1,result=0,closed=0;
    uint8_t head[32768],*wire=NULL;
    size_t used=0,allocated=0;
    SSL_CTX *ctx=NULL;
    SSL *ssl=NULL;
    sigset_t block,old;
    sigemptyset(&block);
    sigaddset(&block,SIGPIPE);
    if(pthread_sigmask(SIG_BLOCK,&block,&old)) {vmhttp_thread_leave();return 0;}
    int persistent=!n && !strcmp(verb,"GET") && !strcmp(host,"mail.proton.me") &&
                   !strncmp(path,"/api/",5);
    int64_t born=start;
    size_t len=vmhttp_head((const uint8_t*)verb,strlen(verb),(const uint8_t*)host,strlen(host),
       (const uint8_t*)path,strlen(path),(const uint8_t*)lines,strlen(lines),n,persistent,head,sizeof(head));
    if(!len || len>sizeof(head)) goto done;
    if(persistent && (ssl=take_read(start,&born))) {
        fd=SSL_get_fd(ssl);
        goto connected;
    }
    ctx=SSL_CTX_new(TLS_client_method());
    if(!ctx || !SSL_CTX_set_min_proto_version(ctx,TLS1_2_VERSION)) goto done;
#if defined(__linux__) && !defined(VM_TLS_TEST)
    if(!SSL_CTX_load_verify_locations(ctx,"/etc/ssl/certs/ca-certificates.crt",NULL)) goto done;
#else
    if(!SSL_CTX_set_default_verify_paths(ctx)) goto done;
#endif
    SSL_CTX_set_verify(ctx,SSL_VERIFY_PEER,NULL);
    ssl=SSL_new(ctx);
    if(!ssl) goto done;
    SSL_set_hostflags(ssl,X509_CHECK_FLAG_NO_PARTIAL_WILDCARDS);
    if(!SSL_set1_host(ssl,host) || !SSL_set_tlsext_host_name(ssl,host)) goto done;
    fd=dial(host,until);
    if(fd<0 || !SSL_set_fd(ssl,fd)) goto done;
    for(;;) {
        ERR_clear_error();
        int rc=SSL_connect(ssl);
        if(rc==1) break;
        if(!again(ssl,SSL_get_error(ssl,rc),until)) goto done;
    }
    if(SSL_get_verify_result(ssl)!=X509_V_OK || millis()>=until) goto done;
connected:
    until=start+1000*total_seconds;
    if(!send_bytes(ssl,head,len,until) || !send_bytes(ssl,body,n,until)) goto done;
    const size_t limit=cap+1048576;
    while(millis()<until) {
        if(used==allocated) {
            size_t next=allocated?allocated*2:16384;
            if(next>limit) next=limit;
            if(next==allocated) goto done;
            uint8_t *p=malloc(next);
            if(!p) goto done;
            if(used) memcpy(p,wire,used);
            if(wire) {OPENSSL_cleanse(wire,used);free(wire);}
            wire=p;allocated=next;
        }
        ERR_clear_error();
        int rc=SSL_read(ssl,wire+used,(int)(allocated-used));
        if(rc>0) {
            used+=(size_t)rc;
            if(!persistent) continue;
            uint64_t frame=vmhttp_frame(wire,used,cap);
            if(!frame) continue;
            if(frame>2 || !decode_reply(wire,used,0,out,owned,cap,meta)) goto done;
            result=1;
            if(frame==2 && !SSL_has_pending(ssl) && !SSL_get_shutdown(ssl)) {
                save_read(ssl,born);
                ssl=NULL;
                fd=-1;
            }
            break;
        }
        int err=SSL_get_error(ssl,rc);
        if(again(ssl,err,until)) continue;
        closed=err==SSL_ERROR_ZERO_RETURN;
        if(!closed && err!=SSL_ERROR_SYSCALL &&
           !(err==SSL_ERROR_SSL && ERR_GET_REASON(ERR_peek_last_error())==SSL_R_UNEXPECTED_EOF_WHILE_READING)) goto done;
        if(used && decode_reply(wire,used,closed,out,owned,cap,meta)) result=1;
        break;
    }
done:
    if(!result && millis()>=until) result=-1;
    if(wire) {OPENSSL_cleanse(wire,used);free(wire);}
    OPENSSL_cleanse(head,sizeof(head));
    SSL_free(ssl);
    SSL_CTX_free(ctx);
    if(fd>=0) close(fd);
#ifdef __linux__
    if(!sigismember(&old,SIGPIPE)) {
        struct timespec zero={0,0};
        sigtimedwait(&block,NULL,&zero);
    }
#endif
    pthread_sigmask(SIG_SETMASK,&old,NULL);
    vmhttp_thread_leave();
    return result;
}

int vm_exchange(const char *host,const char *path,const char *verb,const char *lines,
                const uint8_t *body,size_t n,uint8_t *out,size_t cap,uint64_t meta[3],
                int connect_seconds,int total_seconds) {
    return exchange_impl(host,path,verb,lines,body,n,out,NULL,cap,meta,connect_seconds,total_seconds);
}

int vm_exchange_alloc(const char *host,const char *path,const char *verb,const char *lines,
                      const uint8_t *body,size_t n,uint8_t **out,size_t cap,uint64_t meta[3],
                      int connect_seconds,int total_seconds) {
    *out=NULL;
    return exchange_impl(host,path,verb,lines,body,n,NULL,out,cap,meta,connect_seconds,total_seconds);
}
