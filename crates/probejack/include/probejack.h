/* probejack.h: C / C++ side of the connection layer. Link libprobejack (cdylib or staticlib) once.
 *
 * Every macro below costs one relaxed load of pj_level when its category is off, and does not evaluate its
 * arguments. Environment: PROBEJACK, MPK_PROBEJACK_SHM, MPK_PROBEJACK_OUT, MPK_PROBEJACK_CTL (see README). */
#ifndef PROBEJACK_H
#define PROBEJACK_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define PJ_EVENTS 1u
#define PJ_FRAMES 2u
#define PJ_DIGESTS 4u
#define PJ_COUNTERS 8u
#define PJ_ALL 15u /* does not include PJ_HAZARDS */
#define PJ_HAZARDS 32u /* GPU hazard events, MPK_PROBEJACK_LEVEL=hazards */
#define PJ_CAPTURE 16u /* set while a capture sink is registered; never set by the environment */

#define PJ_K_EVENT 0
#define PJ_K_PASS 1
#define PJ_K_TARGET 2
#define PJ_K_COUNTER 3
#define PJ_K_LABEL 5

#define PJ_USER_MIN 0x1000u /* application event ids start here */

extern volatile uint32_t pj_level; /* the level word: bits above */

uint32_t pj_init_from_env(void); /* returns the level in force; 0 = everything off */
void pj_shutdown(void);
void pj_set_level(uint32_t level);
uint32_t pj_name(uint8_t kind, const char *name); /* intern a name; the macros cache the result */
void pj_event(uint32_t id, uint64_t a, uint64_t b);
void pj_schema(uint32_t id, const char *schema); /* "name|field:type,..." (types u8..u64 i8..i64 f32 f64 bool addr) */
void pj_record_bytes(uint32_t id, const void *p, size_t len); /* packed fields, at most 128 bytes */
void pj_frame_begin(uint64_t n);
void pj_frame_end(uint64_t n);
void pj_pass_i(uint32_t begin, uint32_t idx);
void pj_gpu_time_i(uint32_t idx, uint64_t ns);
void pj_digest_i(uint32_t idx, const void *p, size_t len);
void pj_digest_value_i(uint32_t idx, uint64_t v);
void pj_counter_add_i(uint32_t idx, uint64_t n);
void pj_target_info(const char *name, const char *text); /* e.g. "gbuf.albedo", "1920x1080 rgba8" */
void pj_set_switch(const char *name, const char *value);
void pj_set_cache_key(const char *key);
void pj_set_kv(const char *key, const char *value);
void pj_write_identity(void);
uint64_t pj_digest64(const void *p, size_t len); /* lane a of the shared 128-bit digest (docs/formats.md) */

/* The one call that makes an output capturable: digest to the ring (when digests are on) and the image to the
 * registered capture sink (when there is one). fmt: "rgba8", "bgra8", "r8", "rg8", "r16f", "rgba16f", "r32f", "rgba32f". */
void pj_target(const char *name, const char *fmt, uint32_t width, uint32_t height, size_t row_bytes, const void *data);

/* A capture sink: a table of optional callbacks; the library copies the table. NULL removes the sink. Returns 0. */
typedef struct pj_sink {
  void *user;
  void (*frame_begin)(void *user, uint64_t frame);
  void (*frame_end)(void *user, uint64_t frame);
  void (*pass)(void *user, int begin, const char *name);
  void (*gpu_time)(void *user, const char *pass, uint64_t ns);
  void (*target)(void *user, uint64_t frame, const char *name, const char *fmt, uint32_t w, uint32_t h, size_t row_bytes, const uint8_t *data);
  void (*finish)(void *user); /* from pj_shutdown */
} pj_sink;
int pj_set_capture_sink(const pj_sink *sink);

/* ---- GPU hazard events (read by runkit-hazards, see crates/probejack/README.md "GPU hazard events") ----
 * Handles are any stable 64-bit ids (pointer, index, hash); PJ_NONE = unknown. cb should be a submission id
 * (pj_hz_submission_id), not a pooled command buffer's address. Off = PJ_ON test only. */
#define PJ_NONE UINT64_C(0xffffffffffffffff)
enum { PJ_RES_OTHER = 0, PJ_RES_BUFFER = 1, PJ_RES_TEXTURE = 2, PJ_RES_HEAP = 3, PJ_RES_ACCEL = 4 };
enum { PJ_DESTROYED = 0, PJ_KEPT = 1 };            /* resource_destroy reason: only PJ_DESTROYED ends the resource */
enum { PJ_BACKING_UNSPECIFIED = 0, PJ_BACKING_SHARED = 1, PJ_BACKING_COPIED = 2 }; /* resource_create_backed: copied = source memory is copied into a GPU object, a CPU write to the source is not a hazard */
enum { PJ_UPLOADED = 0, PJ_SKIPPED_UNCHANGED = 1, PJ_KEPT_OLD_COPY = 2, PJ_DEFERRED = 3 }; /* upload_decided: what the producer did about a noticed source write */
enum { PJ_W_COPY = 0, PJ_W_COMPUTE = 1, PJ_W_RENDER = 2 };
enum { PJ_SCOPE_BUFFERS = 1, PJ_SCOPE_TEXTURES = 2, PJ_SCOPE_RENDER_TARGETS = 4, PJ_SCOPE_ALL = 7 };
uint64_t pj_hz_submission_id(void);
size_t pj_hz_cost_lines(uint64_t frames, double frame_ms, char *buf, size_t cap); /* self-cost meter: 'probe-cost ...' lines; returns the length needed */
int pj_hz_set_sample(const char *kind, uint32_t n); /* write 1 in n events of a kind ("read"); skipped ones are counted exactly */
void pj_hz_publish_coverage(void); /* per-kind emitted/dropped/lost into the trace meta and identity (pj_shutdown does it too) */
void pj_hz_cb_encode(uint64_t cb, uint64_t queue);
void pj_hz_cb_commit(uint64_t cb, uint64_t queue);
void pj_hz_cb_scheduled(uint64_t cb, uint64_t queue);
void pj_hz_cb_completed(uint64_t cb, uint64_t queue);
void pj_hz_barrier(uint64_t cb, uint64_t scope);
void pj_hz_fence_signal(uint64_t cb, uint64_t fence, uint64_t value, uint64_t queue);
void pj_hz_fence_wait(uint64_t cb, uint64_t fence, uint64_t value, uint64_t queue);
void pj_hz_event_signal(uint64_t cb, uint64_t event, uint64_t value, uint64_t queue);
void pj_hz_event_wait(uint64_t cb, uint64_t event, uint64_t value, uint64_t queue);
void pj_hz_residency_add(uint64_t set, uint64_t res);
void pj_hz_residency_remove(uint64_t set, uint64_t res);
void pj_hz_residency_commit(uint64_t set, uint64_t queue);
void pj_hz_residency_attach(uint64_t set, uint64_t queue);
void pj_hz_residency_use(uint64_t set, uint64_t cb);
void pj_hz_table_bind(uint64_t table, uint64_t cb);
void pj_hz_table_update(uint64_t table, uint64_t slot, uint64_t res);
void pj_hz_read(uint64_t res, uint64_t cb, uint64_t program, uint64_t gen);
void pj_hz_cpu_write(uint64_t res, uint64_t gen, uint64_t off, uint64_t size);
void pj_hz_cpu_upload(uint64_t res, uint64_t gen, uint64_t off, uint64_t size);
void pj_hz_resource_create(uint64_t res, uint32_t kind, uint64_t size, uint32_t resident, uint64_t replaces);
void pj_hz_resource_create_backed(uint64_t res, uint32_t kind, uint64_t size, uint32_t resident, uint64_t replaces, uint32_t backing);
void pj_hz_upload_decided(uint64_t res, uint64_t gen, uint32_t decision); /* at every exit of the upload decision; runkit-hazards: STALE_READ only for kept_old_copy/deferred */
void pj_hz_resource_destroy(uint64_t res, uint32_t reason);
void pj_hz_gpu_write(uint64_t res, uint64_t cb, uint32_t how, uint64_t gen);
void pj_hz_label(uint64_t obj, const char *name);

#define PJ_ON(bits) (__atomic_load_n(&pj_level, __ATOMIC_RELAXED) & (bits))

/* one cached index per call site; the race is benign: every thread computes the same value */
#define PJ_IDX_(kind, name) \
  (__extension__({ static uint32_t pj_c_; uint32_t pj_v_ = __atomic_load_n(&pj_c_, __ATOMIC_RELAXED); \
    if (!pj_v_) { pj_v_ = pj_name((kind), (name)) + 1u; __atomic_store_n(&pj_c_, pj_v_, __ATOMIC_RELAXED); } \
    pj_v_ - 1u; }))

#define PJ_EVENT(id, a, b) do { if (PJ_ON(PJ_EVENTS)) pj_event((id), (a), (b)); } while (0)
/* Typed event: `rec` is a packed struct whose fields match `schema` in order, e.g.
 *   struct __attribute__((packed)) { uint32_t obj; float x, y, z; uint32_t ret; uint64_t caller, frame; } r = {...};
 *   PJ_RECORD(0x1400, "lookup_call|obj:u32,x:f32,y:f32,z:f32,ret:u32,caller:addr,frame:u64", r);
 * Query it with tools/ringtrace/ringtrace-query.py (see docs/add-a-probe.md). The schema is sent once per call site. */
#define PJ_RECORD(id, schema, rec) do { if (PJ_ON(PJ_EVENTS)) { static int pj_s_; \
    if (!__atomic_load_n(&pj_s_, __ATOMIC_RELAXED)) { pj_schema((id), (schema)); __atomic_store_n(&pj_s_, 1, __ATOMIC_RELAXED); } \
    pj_record_bytes((id), &(rec), sizeof(rec)); } } while (0)
#define PJ_PASS_BEGIN(name) do { if (PJ_ON(PJ_FRAMES | PJ_CAPTURE)) pj_pass_i(1, PJ_IDX_(PJ_K_PASS, name)); } while (0)
#define PJ_PASS_END(name) do { if (PJ_ON(PJ_FRAMES | PJ_CAPTURE)) pj_pass_i(0, PJ_IDX_(PJ_K_PASS, name)); } while (0)
#define PJ_GPU_TIME(name, ns) do { if (PJ_ON(PJ_FRAMES | PJ_CAPTURE)) pj_gpu_time_i(PJ_IDX_(PJ_K_PASS, name), (ns)); } while (0)
#define PJ_DIGEST(name, ptr, len) do { if (PJ_ON(PJ_DIGESTS)) pj_digest_i(PJ_IDX_(PJ_K_TARGET, name), (ptr), (len)); } while (0)
#define PJ_DIGEST_VALUE(name, v) do { if (PJ_ON(PJ_DIGESTS)) pj_digest_value_i(PJ_IDX_(PJ_K_TARGET, name), (v)); } while (0)
#define PJ_TARGET(name, fmt, w, h, row_bytes, ptr) do { if (PJ_ON(PJ_DIGESTS | PJ_CAPTURE)) pj_target((name), (fmt), (w), (h), (row_bytes), (ptr)); } while (0)
#define PJ_COUNTER(name, n) do { if (PJ_ON(PJ_COUNTERS)) pj_counter_add_i(PJ_IDX_(PJ_K_COUNTER, name), (n)); } while (0)

/* hazard call sites */
#define PJ_HZ_CB_ENCODE(cb, queue) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_cb_encode(cb, queue); } while (0)
#define PJ_HZ_CB_COMMIT(cb, queue) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_cb_commit(cb, queue); } while (0)
#define PJ_HZ_CB_SCHEDULED(cb, queue) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_cb_scheduled(cb, queue); } while (0)
#define PJ_HZ_CB_COMPLETED(cb, queue) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_cb_completed(cb, queue); } while (0)
#define PJ_HZ_BARRIER(cb, scope) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_barrier(cb, scope); } while (0)
#define PJ_HZ_FENCE_SIGNAL(cb, fence, value, queue) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_fence_signal(cb, fence, value, queue); } while (0)
#define PJ_HZ_FENCE_WAIT(cb, fence, value, queue) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_fence_wait(cb, fence, value, queue); } while (0)
#define PJ_HZ_EVENT_SIGNAL(cb, event, value, queue) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_event_signal(cb, event, value, queue); } while (0)
#define PJ_HZ_EVENT_WAIT(cb, event, value, queue) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_event_wait(cb, event, value, queue); } while (0)
#define PJ_HZ_RESIDENCY_ADD(set, res) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_residency_add(set, res); } while (0)
#define PJ_HZ_RESIDENCY_REMOVE(set, res) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_residency_remove(set, res); } while (0)
#define PJ_HZ_RESIDENCY_COMMIT(set, queue) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_residency_commit(set, queue); } while (0)
#define PJ_HZ_RESIDENCY_ATTACH(set, queue) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_residency_attach(set, queue); } while (0)
#define PJ_HZ_RESIDENCY_USE(set, cb) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_residency_use(set, cb); } while (0)
#define PJ_HZ_TABLE_BIND(table, cb) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_table_bind(table, cb); } while (0)
#define PJ_HZ_TABLE_UPDATE(table, slot, res) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_table_update(table, slot, res); } while (0)
#define PJ_HZ_READ(res, cb, program, gen) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_read(res, cb, program, gen); } while (0)
#define PJ_HZ_CPU_WRITE(res, gen, off, size) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_cpu_write(res, gen, off, size); } while (0)
#define PJ_HZ_CPU_UPLOAD(res, gen, off, size) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_cpu_upload(res, gen, off, size); } while (0)
#define PJ_HZ_RESOURCE_CREATE(res, kind, size, resident, replaces) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_resource_create((res), (kind), (size), (resident), (replaces)); } while (0)
#define PJ_HZ_RESOURCE_CREATE_BACKED(res, kind, size, resident, replaces, backing) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_resource_create_backed((res), (kind), (size), (resident), (replaces), (backing)); } while (0)
#define PJ_HZ_UPLOAD_DECIDED(res, gen, decision) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_upload_decided((res), (gen), (decision)); } while (0)
#define PJ_HZ_RESOURCE_DESTROY(res, reason) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_resource_destroy((res), (reason)); } while (0)
#define PJ_HZ_GPU_WRITE(res, cb, how, gen) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_gpu_write((res), (cb), (how), (gen)); } while (0)
#define PJ_HZ_LABEL(obj, name) do { if (PJ_ON(PJ_HAZARDS)) pj_hz_label((obj), (name)); } while (0)

#ifdef __cplusplus
}
#endif
#endif
