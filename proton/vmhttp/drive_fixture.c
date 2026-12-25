#include <stdlib.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <arpa/inet.h>
int fixture_connect(void) {
    struct sockaddr_in a={0};
    a.sin_family=AF_INET;
    a.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    a.sin_port=htons(atoi(getenv("VM_FIXTURE_PORT")));
    int fd=socket(AF_INET,SOCK_STREAM,0);
    if(fd<0 || connect(fd,(struct sockaddr*)&a,sizeof(a)) || fcntl(fd,F_SETFL,O_NONBLOCK)) return -1;
    return fd;
}
