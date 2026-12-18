/* Records two frames with the C API: a 4x4 RGBA8 gradient target, a buffer range and a GPU time.
 *
 *   cargo build --release -p framediff
 *   clang -I include examples/c/record.c target/release/libframediff.a -o record && ./record out/c-run
 *
 * (on macOS, add -framework Foundation only if your linker asks for it; the library itself uses libc only). */
#include <stdio.h>
#include <string.h>
#include "framediff.h"

#define CHECK(x) do { if ((x) < 0) { fprintf(stderr, "framediff: %s\n", fd_last_error()); return 1; } } while (0)

int main(int argc, char **argv) {
  const char *dir = argc > 1 ? argv[1] : "out/c-run";
  FdRun *run = fd_run_create(dir, "c example");
  if (!run) { fprintf(stderr, "framediff: %s\n", fd_last_error()); return 1; }
  CHECK(fd_run_meta(run, "scene", "c-example"));
  for (uint64_t n = 0; n < 2; n++) {
    unsigned char px[4 * 4 * 4];
    for (int y = 0; y < 4; y++)
      for (int x = 0; x < 4; x++) {
        unsigned char *p = px + (y * 4 + x) * 4;
        p[0] = (unsigned char)(x * 60); p[1] = (unsigned char)(y * 60); p[2] = (unsigned char)(n * 100); p[3] = 255;
      }
    FdFrame *f = fd_frame_begin(run, n);
    FdPass *p = fd_pass_begin(f, "gradient");
    if (!f || !p) { fprintf(stderr, "framediff: %s\n", fd_last_error()); return 1; }
    CHECK(fd_pass_gpu_ms(p, 0.25 + 0.01 * (double)n));
    CHECK(fd_pass_program(p, "example-gradient"));
    CHECK(fd_pass_target(p, "color", FD_FORMAT_RGBA8, 4, 4, 16, px));
    CHECK(fd_pass_buffer(p, "constants", 0, "\x01\x02\x03\x04", 4));
    char hex[33];
    CHECK(fd_digest_hex("abc", 3, hex));
    CHECK(fd_pass_buffer_digest(p, "precomputed", 64, 3, hex));
    CHECK(fd_pass_end(p));
    CHECK(fd_frame_finish(f));
  }
  CHECK(fd_run_finish(run));
  printf("wrote %s\n", dir);
  return 0;
}
