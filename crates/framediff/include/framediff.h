/* framediff C API: record per-frame, per-pass GPU output for the framediff tools.
 * Format: docs/framediff/FORMAT.md. Link with libframediff.a (static) or libframediff.dylib / .so.
 *
 * Rules: one open frame per run, one open pass per frame; end the pass, finish the frame, then finish the run.
 * Functions returning int give 0 on success and a negative number on failure; fd_last_error() then names the reason
 * (per thread). Functions returning a pointer give NULL on failure. Strings are NUL-terminated UTF-8. */
#ifndef FRAMEDIFF_H
#define FRAMEDIFF_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct FdRun FdRun;
typedef struct FdFrame FdFrame;
typedef struct FdPass FdPass;

enum {
  FD_FORMAT_R8 = 0,
  FD_FORMAT_RG8 = 1,
  FD_FORMAT_RGBA8 = 2,
  FD_FORMAT_BGRA8 = 3,
  FD_FORMAT_R16F = 4,
  FD_FORMAT_RGBA16F = 5,
  FD_FORMAT_R32F = 6,
  FD_FORMAT_RGBA32F = 7
};

const char *fd_last_error(void);

/* A run is a directory. Fails if a run already exists there. */
FdRun *fd_run_create(const char *dir, const char *producer);
int fd_run_meta(FdRun *run, const char *key, const char *value);
/* Writes framediff.json and frees the run. */
int fd_run_finish(FdRun *run);

FdFrame *fd_frame_begin(FdRun *run, uint64_t number);
int fd_frame_label(FdFrame *frame, const char *label);
/* Writes the frame file and frees the frame. */
int fd_frame_finish(FdFrame *frame);

FdPass *fd_pass_begin(FdFrame *frame, const char *name);
int fd_pass_gpu_ms(FdPass *pass, double milliseconds);
int fd_pass_program(FdPass *pass, const char *program_id);
int fd_pass_verdict(FdPass *pass, const char *verdict);
/* data: height rows of row_bytes bytes; row_bytes >= width * bytes per pixel of the format. */
int fd_pass_target(FdPass *pass, const char *name, uint32_t format, uint32_t width, uint32_t height, size_t row_bytes, const void *data);
/* Records the digest of a buffer range starting at offset. */
int fd_pass_buffer(FdPass *pass, const char *name, uint64_t offset, const void *data, size_t len);
/* Records a range with a digest you computed (32 hex characters, e.g. from fd_digest_hex). */
int fd_pass_buffer_digest(FdPass *pass, const char *name, uint64_t offset, uint64_t length, const char *digest_hex);
/* Ends the pass and frees it. */
int fd_pass_end(FdPass *pass);

/* 128-bit digest as 32 hex characters + NUL (out has room for 33 bytes). */
int fd_digest_hex(const void *data, size_t len, char *out);

/* Only in a library built with the cargo feature "probejack": become the capture sink of a program that uses
 * probejack (pj_target / PJ_TARGET). Reads MPK_PROBEJACK_CAPTURE (run directory) and MPK_PROBEJACK_CAPTURE_FRAMES
 * ("all" or "3,10-20"). Returns 0 installed, 1 not requested (variable unset), -1 failure (fd_last_error).
 * Call after pj_init_from_env(). The run is finished by pj_shutdown(). */
int fd_install_probejack_sink(void);

#ifdef __cplusplus
}
#endif
#endif
