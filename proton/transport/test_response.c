// Standalone, offline tests for callback boundaries. No HTTP library or sockets.
#include <assert.h>
#include "response.h"

#include "../authenticated/vault_buffer.c"

static int calls;
uint64_t vm_auth_result(char *in, size_t n, char *out, size_t size, uint64_t limit, void **extra) {
    calls++;
    if (n > limit) return 0;
    if (n > size) {
        *extra = malloc(n);
        assert(*extra);
        out = *extra;
    }
    memcpy(out, in, n);
    return n;
}

static void vault_test(void) {
    char input[32768], small[16];
    uint8_t result[sizeof(input)];
    memset(input, 42, sizeof(input));
    assert(vm_auth_buffer(input, 5, small, sizeof(small), 16) == 5);
    assert(!overflow && !memcmp(input, small, 5));
    assert(vm_auth_buffer(input, sizeof(input), small, sizeof(small), 20) == 0);
    assert(!overflow);
    assert(vm_auth_buffer(input, sizeof(input), small, sizeof(small), sizeof(input)) == sizeof(input));
    assert(vm_auth_finish(result, sizeof(result)) == sizeof(result));
    assert(!memcmp(input, result, sizeof(input)) && !overflow && !length);
    assert(vm_auth_finish(result, sizeof(result)) == 0 && calls == 3);
    assert(vm_auth_buffer(input, sizeof(input), small, sizeof(small), sizeof(input)) == sizeof(input));
    assert(vm_auth_finish(result, 1) == 0 && !overflow && !length);
}

int main(void) {
    vault_test();
    uint8_t first[16] = {0};
    struct sink sink = { first, 0, sizeof(first) };
    char block[4096];
    memset(block, 42, sizeof(block));
    assert(receive(block, 1, 16, &sink) == 16);
    assert(!pending && sink.out == first);
    assert(receive(block, 1, sizeof(block) - 16, &sink) == sizeof(block) - 16);
    assert(pending && sink.used == sizeof(block));
    for (size_t i = 0; i < sizeof(first); i++) assert(!first[i]);
    while (sink.used < VM_MAX_BODY) assert(receive(block, 1, sizeof(block), &sink) == sizeof(block));
    assert(receive(block, 1, 1, &sink) == 0);
    assert(receive(block, 2, SIZE_MAX, &sink) == 0);
    uint8_t *out = malloc(VM_MAX_BODY);
    assert(out && vm_proton_finish(out, VM_MAX_BODY) == VM_MAX_BODY);
    for (size_t i = 0; i < VM_MAX_BODY; i++) assert(out[i] == 42);
    free(out);
    assert(!pending && !pending_size);
    assert(vm_proton_finish(first, sizeof(first)) == 0);
    sink = (struct sink){first, 0, sizeof(first)};
    assert(receive(block, 1, 512, &sink) == 512);
    assert(vm_proton_finish(first, sizeof(first)) == 0);
    assert(!pending && !pending_size);
    return 0;
}
