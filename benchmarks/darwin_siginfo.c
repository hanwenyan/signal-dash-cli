/* Optional SDK verification, not an application runtime/build dependency.
 * Compile with xcrun clang; checks the actual Darwin headers independently
 * of Python ctypes, and peeks/reaps only this probe's own generated child.
 */
#include <stddef.h>
#include <signal.h>
#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>

#if !defined(__APPLE__) || !defined(__LP64__)
#error This probe checks the 64-bit Darwin ABI only
#endif

_Static_assert(sizeof(siginfo_t) == 104, "Darwin siginfo_t size changed");
_Static_assert(_Alignof(siginfo_t) == 8, "Darwin siginfo_t alignment changed");
_Static_assert(offsetof(siginfo_t, si_pid) == 12, "Darwin si_pid offset changed");
_Static_assert(offsetof(siginfo_t, si_code) == 8, "Darwin si_code offset changed");
_Static_assert(offsetof(siginfo_t, si_status) == 20, "Darwin si_status offset changed");

int main(void) {
    printf("{\"size\":%zu,\"alignment\":%zu,\"pid_offset\":%zu,\"code_offset\":%zu,\"status_offset\":%zu,",
           sizeof(siginfo_t), _Alignof(siginfo_t), offsetof(siginfo_t, si_pid),
           offsetof(siginfo_t, si_code), offsetof(siginfo_t, si_status));
    pid_t child = fork();
    if (child < 0) return 2;
    if (!child) _exit(7);
    siginfo_t info = {0};
    int status;
    if (waitid(P_PID, child, &info, WEXITED | WNOWAIT) != 0) {
        waitpid(child, &status, 0);
        return 3;
    }
    printf("\"exit_code\":%d,\"child_code\":%d,\"pid_matched\":%s}\n",
           info.si_status, info.si_code, info.si_pid == child ? "true" : "false");
    return waitpid(child, &status, 0) == child && info.si_status == 7 && info.si_pid == child ? 0 : 4;
}
