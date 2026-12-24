// Link-time-only fixture. No curl or network.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
uint64_t vm_alias_fetch(const uint8_t *key, size_t n, const uint8_t *verb, size_t m,
                        const uint8_t *route, size_t len, const uint8_t *body, size_t b,
                        uint8_t *out, size_t cap) {
    static int step=0;
    if(n!=17 || memcmp(key,"synthetic-key-123",17) || step>2) return 0;
    char name[]="REPLY0";
    name[5]+=step++;
    const char *r=getenv(name);
    if (!r || strlen(r)<=m+len+2+b || memcmp(r,verb,m) || r[m]!=' ' ||
        memcmp(r+m+1,route,len) || r[m+1+len]!=' ' || memcmp(r+m+len+2,body,b)) return 0;
    r+=m+len+2+b;
    if (*r++!='|' || strlen(r)>cap) return 0;
    memcpy(out,r,strlen(r));
    return strlen(r);
}
