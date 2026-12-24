// An anonymous inherited pipe only. No terminals, named pipes or regular files.
#include <sys/stat.h>
#include <unistd.h>
#include <stdint.h>
#ifdef __linux__
#include <sys/vfs.h>
#include <linux/magic.h>
#endif

int32_t vm_auth_input_pipe(void) {
    struct stat st;
    if (fstat(STDIN_FILENO, &st) != 0 || !S_ISFIFO(st.st_mode) || st.st_uid != geteuid()) return 0;
#ifdef __APPLE__
    // Darwin marks anonymous pipes 0660. They have no directory entries.
    return st.st_dev == 0 && st.st_nlink == 0;
#elif defined(__linux__)
    struct statfs fs;
    return (st.st_mode & 0077) == 0 && fstatfs(STDIN_FILENO, &fs) == 0 && fs.f_type == PIPEFS_MAGIC;
#else
    return 0;
#endif
}
