// One synchronous result per owner thread. Never replay a vault operation
// to resize the result, since it may have already changed provider state.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

extern uint64_t vm_auth_result(char *, size_t, char *, size_t, uint64_t, void **);

static _Thread_local void *overflow;
static _Thread_local size_t length;

uint64_t vm_auth_finish(uint8_t *out, size_t size) {
    if (!overflow) return 0;
    size_t copied = 0;
    if (out && size == length) {
        memcpy(out, overflow, length);
        copied = length;
    }
    volatile uint8_t *p = overflow;
    while (length) p[--length] = 0;
    free(overflow);
    overflow = NULL;
    return copied;
}

uint64_t vm_auth_buffer(char *input, size_t n, char *out, size_t size, uint64_t limit) {
    vm_auth_finish(NULL, 0);
    uint64_t used = vm_auth_result(input, n, out, size, limit, &overflow);
    if (overflow) length = used;
    return used;
}
