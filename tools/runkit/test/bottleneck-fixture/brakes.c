// Four programs with one known brake each, to test `runkit-critpath bottlenecks`. brakes <code|data|branch|plain> [seconds]
//   code: a chain of blocks spread over 64 MB, linked by direct branches in shuffled order (chain.s, written by the test)
//   data: a pointer chase in random order over 1 GB        branch: a conditional branch on random bits
//   plain: eight independent chains of adds
#include <pthread/qos.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

void chain(long);
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
static uint64_t rnd(void) { static uint64_t x = 88172645463325252ull; x ^= x << 13; x ^= x >> 7; x ^= x << 17; return x; }

__attribute__((noinline)) static uint64_t chase(uint64_t *a, uint64_t p, long n) { for (long i = 0; i < n; i++) p = a[p * 8]; return p; }

__attribute__((noinline)) static long coin(const uint8_t *a, long n) {
    long s = 0, t = 0;
    __asm__ volatile("1: ldrb w9,[%2,%3]\n tbz w9,#0,2f\n add %0,%0,#3\n eor %0,%0,x9\n b 3f\n2: sub %0,%0,#1\n"
                     "3: add %3,%3,#1\n and %3,%3,#0xfffff\n subs %1,%1,#1\n b.ne 1b\n"
                     : "+r"(s), "+r"(n), "+r"(a), "+r"(t) : : "x9", "cc", "memory");
    return s;
}

__attribute__((noinline)) static void plain(long n) {
    __asm__ volatile("1:\n .rept 16\n add x1,x1,#1\n add x2,x2,#1\n add x3,x3,#1\n add x4,x4,#1\n add x5,x5,#1\n add x6,x6,#1\n"
                     " add x7,x7,#1\n add x8,x8,#1\n .endr\n subs %0,%0,#1\n b.ne 1b\n"
                     : "+r"(n) : : "x1", "x2", "x3", "x4", "x5", "x6", "x7", "x8", "cc");
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    const char *m = argv[1];
    double seconds = argc > 2 ? atof(argv[2]) : 8;
    uint64_t *a = 0, p = 0;
    uint8_t *b = 0;
    pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0);
    if (!strcmp(m, "data")) {
        size_t n = (1ull << 30) / 64;
        uint32_t *q = malloc(n * 4);
        a = malloc(n * 64);
        for (size_t i = 0; i < n; i++) q[i] = i;
        for (size_t i = n - 1; i; i--) { size_t j = rnd() % i; uint32_t t = q[i]; q[i] = q[j]; q[j] = t; }
        for (size_t i = 0; i < n; i++) a[i * 8] = q[i];
        free(q);
    }
    if (!strcmp(m, "branch")) { b = malloc(1 << 20); for (int i = 0; i < 1 << 20; i++) b[i] = rnd() >> 33; }
    puts("ready");
    fflush(stdout);
    for (double end = now() + seconds; now() < end;) {
        if (a) p = chase(a, p, 100000);
        else if (b) p += coin(b, 1 << 20);
        else if (*m == 'c') chain(1);
        else plain(200000);
    }
    printf("%s %llu\n", m, (unsigned long long)p);
    return 0;
}
