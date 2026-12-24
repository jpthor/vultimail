// Interoperable v1 files. Keys stay in this short-lived process. No
// credential store, external command, plaintext temporary file or overwrite.
#include <stdint.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/file.h>
#include <sys/resource.h>
#include <openssl/evp.h>
#include <openssl/rand.h>
#include <openssl/sha.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <errno.h>
#include <limits.h>
#define MAGIC "VultiMail backup 1\n"
enum { HEADER=sizeof(MAGIC)-1, OVERHEAD=HEADER+12+16, LIMIT=256*1024*1024 };
static unsigned char key[32];
static int keyfd=-1, archivefd=-1;

static int filename(char *dst,const uint8_t *path,size_t n) {
    if(!n || n>=PATH_MAX-18 || memchr(path,0,n)) return 0;
    memcpy(dst,path,n);dst[n]=0;return 1;
}
int vm_backup_vacant(const uint8_t *path,size_t n) {
    char file[PATH_MAX];struct stat st;
    return filename(file,path,n) && lstat(file,&st)<0 && errno==ENOENT;
}
static int source(const uint8_t *path,size_t n,off_t *size) {
    char file[PATH_MAX];struct stat st;
    if(!filename(file,path,n)) return -1;
    int fd=open(file,O_RDONLY|O_CLOEXEC|O_NONBLOCK|O_NOFOLLOW);
    if(fd<0) return -1;
    if(fstat(fd,&st)||!S_ISREG(st.st_mode)||st.st_uid!=geteuid()||
       (st.st_mode&077)||st.st_nlink!=1||flock(fd,LOCK_EX|LOCK_NB)){
        close(fd);return -1;
    }
    *size=st.st_size;return fd;
}
static int read_exact(int fd,unsigned char *data,size_t len) {
    while(len) {
        ssize_t r=read(fd,data,len);
        if(r<0 && errno==EINTR) continue;
        if(r<=0) return 0;
        data+=r;len-=(size_t)r;
    }
    unsigned char b;
    return read(fd,&b,1)==0;
}
int32_t vm_backup_publish(const uint8_t *path,size_t n,const uint8_t *data,size_t len) {
    char file[PATH_MAX],tmp[PATH_MAX];
    if(!filename(file,path,n)||!len||len>LIMIT) return 0;
    snprintf(tmp,sizeof tmp,"%s.XXXXXX",file);
    int fd=mkstemp(tmp);
    if(fd<0) return 0;
    while(len) {
        ssize_t w=write(fd,data,len);
        if(w<0 && errno==EINTR) continue;
        if(w<=0) break;
        data+=w;len-=(size_t)w;
    }
    int ok=!len && !fsync(fd);
    if(close(fd)||!ok||link(tmp,file)) ok=0;
    unlink(tmp);
    return ok;
}
int32_t vm_backup_key(const uint8_t *path,size_t n,int32_t generate) {
    struct rlimit zero={0,0};
    if(geteuid()==0 || getuid()!=geteuid() || setrlimit(RLIMIT_CORE,&zero)) return 0;
    umask(077);
    if(generate) {
        int ok=RAND_bytes(key,32)==1 && vm_backup_publish(path,n,key,32);
        OPENSSL_cleanse(key,32);
        return ok;
    }
    off_t size;
    keyfd=source(path,n,&size);
    return keyfd>=0 && size==32 && read_exact(keyfd,key,32);
}
int32_t vm_backup_finish(void) {
    OPENSSL_cleanse(key,32);
    if(keyfd>=0) close(keyfd);
    if(archivefd>=0) close(archivefd);
    keyfd=archivefd=-1;
    return 1;
}
int32_t vm_backup_store(const uint8_t *path,size_t n,const uint8_t *plain,size_t len) {
    if(keyfd<0||!len||len>LIMIT-OVERHEAD) return 0;
    unsigned char *buf=malloc(len+OVERHEAD);
    if(!buf) return 0;
    memcpy(buf,MAGIC,HEADER);
    EVP_CIPHER_CTX *ctx=EVP_CIPHER_CTX_new();
    int written=0,extra=0;
    unsigned char *iv=buf+HEADER,*body=iv+12;
    int ok=ctx && RAND_bytes(iv,12)==1 &&
        EVP_EncryptInit_ex(ctx,EVP_aes_256_gcm(),NULL,key,iv)==1 &&
        EVP_EncryptUpdate(ctx,NULL,&extra,buf,HEADER)==1 &&
        EVP_EncryptUpdate(ctx,body,&written,plain,(int)len)==1 && written==(int)len &&
        EVP_EncryptFinal_ex(ctx,body+written,&extra)==1 && extra==0 &&
        EVP_CIPHER_CTX_ctrl(ctx,EVP_CTRL_GCM_GET_TAG,16,body+written)==1 &&
        vm_backup_publish(path,n,buf,len+OVERHEAD);
    EVP_CIPHER_CTX_free(ctx);free(buf);
    return ok;
}
uint64_t vm_backup_open(const uint8_t *path,size_t n) {
    off_t size;
    archivefd=source(path,n,&size);
    if(archivefd<0 || size<=OVERHEAD || size>LIMIT) return 0;
    return (uint64_t)size-OVERHEAD+64;
}
int32_t vm_backup_load(uint8_t *out,size_t cap) {
    if(archivefd<0 || keyfd<0 || cap<=64 || cap>LIMIT-OVERHEAD+64) return 0;
    size_t len=cap-64;
    unsigned char *buf=malloc(len+OVERHEAD);
    if(!buf) return 0;
    EVP_CIPHER_CTX *ctx=EVP_CIPHER_CTX_new();
    unsigned char *iv=buf+HEADER,*body=iv+12,hash[32],tail[16];
    int written=0,extra=0;
    int ok=ctx && read_exact(archivefd,buf,len+OVERHEAD) && !memcmp(buf,MAGIC,HEADER) &&
        EVP_DecryptInit_ex(ctx,EVP_aes_256_gcm(),NULL,key,iv)==1 &&
        EVP_DecryptUpdate(ctx,NULL,&extra,buf,HEADER)==1 &&
        EVP_DecryptUpdate(ctx,out+64,&written,body,(int)len)==1 && written==(int)len &&
        EVP_CIPHER_CTX_ctrl(ctx,EVP_CTRL_GCM_SET_TAG,16,body+written)==1 &&
        EVP_DecryptFinal_ex(ctx,tail,&extra)==1 && extra==0 &&
        SHA256(buf,len+OVERHEAD,hash);
    if(ok) {
        const char *hex="0123456789abcdef";
        for(int i=0;i<32;i++){out[2*i]=hex[hash[i]>>4];out[2*i+1]=hex[hash[i]&15];}
    } else OPENSSL_cleanse(out,cap);
    EVP_CIPHER_CTX_free(ctx);free(buf);
    return ok;
}

int32_t vm_backup_directory(const uint8_t *path,size_t n) {
    char file[PATH_MAX];
    return filename(file,path,n) && !mkdir(file,0700);
}
