/* The calendar set forward, and nothing else (docs/clock-ahead.md).
 *
 * Preloaded, it adds CLOCK_AHEAD seconds to the time of day a program reads.
 * The monotonic clock, which waits and sleeps are timed by, stays as it is;
 * a wait until a time of day is asked of the kernel in the kernel's own time.
 * libfaketime, used first, moved every clock: Python's timed waits then ended
 * DAYS later, and five of the broker's test files hung (2026-12-17). */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdlib.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

static time_t by(void) {
    static time_t seconds;
    static int read_once;
    if (!read_once) {
        const char *said = getenv("CLOCK_AHEAD");
        seconds = said ? (time_t)atoll(said) : 0;
        read_once = 1;
    }
    return seconds;
}

int clock_gettime(clockid_t clock, struct timespec *now) {
    int failed = (int)syscall(SYS_clock_gettime, clock, now);
    if (!failed && (clock == CLOCK_REALTIME || clock == CLOCK_REALTIME_COARSE)) now->tv_sec += by();
    return failed;
}

int gettimeofday(struct timeval *restrict now, void *restrict zone) {
    struct timespec at;
    (void)zone;
    if (clock_gettime(CLOCK_REALTIME, &at)) return -1;
    now->tv_sec = at.tv_sec;
    now->tv_usec = at.tv_nsec / 1000;
    return 0;
}

time_t time(time_t *out) {
    struct timespec at;
    if (clock_gettime(CLOCK_REALTIME, &at)) return (time_t)-1;
    if (out) *out = at.tv_sec;
    return at.tv_sec;
}

int timespec_get(struct timespec *now, int base) {
    return base == TIME_UTC && !clock_gettime(CLOCK_REALTIME, now) ? base : 0;
}

/* A deadline by the calendar, back in the kernel's time. One below 2001 is of a clock that counts from the boot. */
static struct timespec kernels(const struct timespec *until) {
    struct timespec at = *until;
    if (at.tv_sec > 1000000000) at.tv_sec -= by();
    return at;
}

int sem_timedwait(sem_t *restrict sem, const struct timespec *restrict until) {
    int (*next)(sem_t *, const struct timespec *) = (int (*)(sem_t *, const struct timespec *))dlsym(RTLD_NEXT, "sem_timedwait");
    struct timespec at = kernels(until);
    return next(sem, &at);
}

int pthread_cond_timedwait(pthread_cond_t *restrict cond, pthread_mutex_t *restrict mutex, const struct timespec *restrict until) {
    int (*next)(pthread_cond_t *, pthread_mutex_t *, const struct timespec *) =
        (int (*)(pthread_cond_t *, pthread_mutex_t *, const struct timespec *))dlsym(RTLD_NEXT, "pthread_cond_timedwait");
    struct timespec at = kernels(until);
    return next(cond, mutex, &at);
}

int clock_nanosleep(clockid_t clock, int flags, const struct timespec *asked, struct timespec *left) {
    int (*next)(clockid_t, int, const struct timespec *, struct timespec *) =
        (int (*)(clockid_t, int, const struct timespec *, struct timespec *))dlsym(RTLD_NEXT, "clock_nanosleep");
    if (clock == CLOCK_REALTIME && (flags & TIMER_ABSTIME)) {
        struct timespec at = kernels(asked);
        return next(clock, flags, &at, left);
    }
    return next(clock, flags, asked, left);
}
