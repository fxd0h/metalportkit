/* One-file example: a toy "game loop" connected through probejack.
 * Build:  cc -O2 -Iinclude examples/c/demo.c -Ltarget/release -lprobejack -o demo
 * Run:    MPK_PROBEJACK_SHM=demo MPK_PROBEJACK_OUT=out ./demo   (ringtrace-collect --shm demo ... drains it) */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "probejack.h"

static unsigned char target[64 * 64 * 4];

int main(void) {
  pj_init_from_env();                       /* all off unless the environment says otherwise */
  pj_set_cache_key("demo-cache-key");
  pj_set_switch("DEMO_FAST_PATH", getenv("DEMO_FAST_PATH") ? getenv("DEMO_FAST_PATH") : "0");
  pj_target_info("color", "64x64 rgba8");
  for (uint64_t f = 1; f <= 30; f++) {
    pj_frame_begin(f);
    PJ_PASS_BEGIN("geometry");
    for (int i = 0; i < 100; i++) { PJ_COUNTER("draws", 1); PJ_EVENT(PJ_USER_MIN + 1, i, f); }
    memset(target, (int)(f & 0xFF), sizeof target);
    PJ_PASS_END("geometry");
    PJ_GPU_TIME("geometry", 500000 + f * 1000);
    PJ_DIGEST("color", target, sizeof target);
    pj_frame_end(f);
  }
  pj_shutdown();
  puts("demo done");
  return 0;
}
