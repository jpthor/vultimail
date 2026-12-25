#pragma once
#include <stdint.h>
#include <stddef.h>
// Returns 1 on a framed, non-redirect response, -1 on timeout, 0 otherwise.
// meta holds HTTP status, decoded byte count and positive retry delay.
int vm_exchange(const char *host,const char *path,const char *verb,const char *lines,
                const uint8_t *body,size_t n,uint8_t *out,size_t cap,uint64_t meta[3],
                int connect_seconds,int total_seconds);

// Caller owns *out on success. The limit still applies after decompression.
int vm_exchange_alloc(const char *host,const char *path,const char *verb,const char *lines,
                      const uint8_t *body,size_t n,uint8_t **out,size_t cap,uint64_t meta[3],
                      int connect_seconds,int total_seconds);
void vm_exchange_free(uint8_t *out,size_t n);
