#include <stdio.h>
#include <string.h>
static int checksum(const char *s) { int h = 7; while (*s) h = h * 31 + *s++; return h; }
int add_scaled(int a, int b) { return a + b * 3; }
int main(int argc, char **argv) {
    const char *msg = "toy-binary-hello";
    printf("%s %d %d\n", msg, checksum(msg), add_scaled(argc, 2));
    return 0;
}
