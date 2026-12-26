/* ringctl version 1: the layout of the file a program maps for commands (little endian). Writer of the code: src/lib.rs. */
#ifndef RINGCTL_H
#define RINGCTL_H
#include <stdint.h>
#define RINGCTL_MAGIC 0x314c5443474e4952ull /* "RINGCTL1" */
#define RINGCTL_VERSION 1u
enum { RINGCTL_TABLE_AT = 4096, RINGCTL_CMD_AT = 65536, RINGCTL_CMD_CELLS = 64, RINGCTL_CMD_CELL = 512,
       RINGCTL_ANS_AT = 98304, RINGCTL_ANS_CELLS = 32, RINGCTL_ANS_CELL = 16384, RINGCTL_LEN = 622592 };
/* Header: 0 magic u64, 8 version u32, 12 state u32 (1 ready, 2 closed), 16 pid u32, 32 table_len u32;
 * 128 tail u64 (senders, under flock), 256 head u64 (program), 384 frame u64, 392 ticks u64. */
struct ringctl_cell { uint64_t stamp /* seq + 1, written last */; uint32_t len, pad; uint64_t check /* FNV-1a of seq u64, len u32, text */; /* text */ };
#endif
