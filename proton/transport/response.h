// Synchronous calls hand off a single response. The initial span is caller
// storage; overflow is bounded, thread-local and destructively retrieved once.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#define VM_MAX_BODY ((size_t)8388608)

static void erase(void *ptr, size_t n) {
    volatile uint8_t *p = ptr;
    while (n--) *p++ = 0;
}

static _Thread_local uint8_t *pending;
static _Thread_local size_t pending_size;

uint64_t vm_proton_finish(uint8_t *out, size_t len) {
    if (!pending) return 0;
    size_t copied = 0;
    if (out && len == pending_size) {
        memcpy(out, pending, len);
        copied = len;
    }
    erase(pending, pending_size);
    free(pending);
    pending = NULL;
    pending_size = 0;
    return copied;
}

struct sink { uint8_t *out; size_t used, capacity; };

static size_t receive(char *buf, size_t size, size_t count, void *opaque) {
    struct sink *s = opaque;
    if (size && count > (VM_MAX_BODY - s->used) / size) return 0;
    size_t n = count * size;
    if (s->used + n > s->capacity) {
        size_t cap = s->capacity ? s->capacity : 1;
        while (cap < s->used + n) cap *= 2;
        if (cap > VM_MAX_BODY) cap = VM_MAX_BODY;
        uint8_t *next = malloc(cap);
        if (!next) return 0;
        memcpy(next, s->out, s->used);
        erase(s->out, s->used);
        free(pending);
        pending = s->out = next;
        s->capacity = cap;
    }
    memcpy(s->out + s->used, buf, n);
    s->used += n;
    if (pending) pending_size = s->used;
    return n;
}
