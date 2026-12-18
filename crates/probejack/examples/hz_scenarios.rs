//! Synthetic producer for the hazard events: one named scenario per class, a positive (the hazard is there) and a
//! negative (the same work, correctly ordered). Used by `tools/runkit/test/test_probejack_hazards.py`, which collects the
//! ring and runs `runkit-hazards` on it. No GPU involved.
//!
//!   MPK_PROBEJACK_LEVEL=hazards MPK_PROBEJACK_SHM=name hz_scenarios <scenario>
//!   hz_scenarios --list
use probejack::hz::{self, Backing, Decision, Reason, ResKind, Write, NONE};

const QA: u64 = 1;
const QB: u64 = 2;
const R: u64 = 0x1000; // a resource
const SET: u64 = 0x2000;
const TAB: u64 = 0x3000;
const EV: u64 = 0x4000;
const PROG: u64 = 0x5000;

/// A reader submission on `q` that reads `res`, committed and completed.
fn read_cb(q: u64, res: u64, gen: u64, complete: bool) -> u64 {
    let cb = hz::submission_id();
    hz::cb_encode(cb, q);
    hz::read(res, cb, PROG, gen);
    hz::cb_commit(cb, q);
    if complete {
        hz::cb_completed(cb, q);
    }
    cb
}

/// An unrelated, completed submission: a trace in which completions were observed at all.
fn warmup() {
    let _ = read_cb(QB, R + 0x900, NONE, true);
}

fn upload_then_create() {
    hz::resource_create(R, ResKind::Buffer, 4096, true, NONE);
    hz::cpu_upload(R, 1, 0, 0);
}

fn run(name: &str) -> bool {
    match name {
        // CPU write while a command buffer that reads the resource is still in flight
        "wwif_pos" => {
            warmup();
            upload_then_create();
            let _ = read_cb(QA, R, 1, false);
            hz::cpu_write(R, 2, 0, 64);
        }
        "wwif_neg" => {
            upload_then_create();
            let cb = read_cb(QA, R, 1, false);
            // the completion handler runs on another thread; the write happens after it
            std::thread::spawn(move || hz::cb_completed(cb, QA)).join().unwrap();
            hz::cpu_write(R, 2, 0, 64);
        }
        // queue A writes, queue B reads: with no event wait the read is not ordered (Metal 4 queues are independent)
        "rbwo_pos" | "rbwo_neg" => {
            hz::resource_create(R, ResKind::Texture, 1 << 20, true, NONE);
            let w = hz::submission_id();
            hz::cb_encode(w, QA);
            hz::gpu_write(R, w, Write::Compute, 1);
            hz::cb_commit(w, QA);
            hz::event_signal(w, EV, 7, QA);
            let r = hz::submission_id();
            hz::cb_encode(r, QB);
            if name == "rbwo_neg" {
                hz::event_wait(r, EV, 7, QB);
            }
            hz::read(R, r, PROG, 1);
            hz::cb_commit(r, QB);
            hz::cb_completed(w, QA);
            hz::cb_completed(r, QB);
        }
        // a wait for an older value does not order a write signalled at a newer one
        "rbwo_wait_older" => {
            hz::resource_create(R, ResKind::Texture, 1 << 20, true, NONE);
            let w = hz::submission_id();
            hz::cb_encode(w, QA);
            hz::gpu_write(R, w, Write::Copy, 1);
            hz::cb_commit(w, QA);
            hz::event_signal(w, EV, 9, QA);
            let r = hz::submission_id();
            hz::cb_encode(r, QB);
            hz::event_wait(r, EV, 3, QB);
            hz::read(R, r, PROG, 1);
            hz::cb_commit(r, QB);
        }
        "rbwo_barrier_same_cb" => {
            hz::resource_create(R, ResKind::Texture, 1 << 20, true, NONE);
            let c = hz::submission_id();
            hz::cb_encode(c, QA);
            hz::gpu_write(R, c, Write::Render, 1);
            hz::barrier(c, hz::scope::TEXTURES);
            hz::read(R, c, PROG, 1);
            hz::cb_commit(c, QA);
        }
        // a read bound to an older generation than the newest write
        "stale_pos" => {
            upload_then_create();
            hz::cpu_upload(R, 2, 0, 0);
            let _ = read_cb(QA, R, 1, true);
        }
        "stale_neg" => {
            upload_then_create();
            hz::cpu_upload(R, 2, 0, 0);
            let _ = read_cb(QA, R, 2, true);
        }
        // residency: a read of a resource that no committed set holds
        "notres_pos" => {
            hz::resource_create(R, ResKind::Buffer, 4096, false, NONE);
            hz::cpu_upload(R, 1, 0, 0);
            hz::residency_commit(SET, QA); // a set exists and is committed, but R is not in it
            hz::residency_attach(SET, QA);
            let _ = read_cb(QA, R, 1, true);
        }
        "notres_neg" => {
            hz::resource_create(R, ResKind::Buffer, 4096, false, NONE);
            hz::cpu_upload(R, 1, 0, 0);
            hz::residency_add(SET, R);
            hz::residency_commit(SET, QA);
            hz::residency_attach(SET, QA);
            let _ = read_cb(QA, R, 1, true);
        }
        // the set holds R but is attached to queue A only: a CB on queue B does not see it
        "notres_other_queue" => {
            hz::resource_create(R, ResKind::Buffer, 4096, false, NONE);
            hz::cpu_upload(R, 1, 0, 0);
            hz::residency_add(SET, R);
            hz::residency_commit(SET, QA);
            hz::residency_attach(SET, QA);
            let _ = read_cb(QB, R, 1, true);
        }
        // ... unless that CB uses the set itself
        "notres_use_set" => {
            hz::resource_create(R, ResKind::Buffer, 4096, false, NONE);
            hz::cpu_upload(R, 1, 0, 0);
            hz::residency_add(SET, R);
            hz::residency_commit(SET, QA);
            hz::residency_attach(SET, QA);
            let cb = hz::submission_id();
            hz::cb_encode(cb, QB);
            hz::residency_use(SET, cb);
            hz::read(R, cb, PROG, 1);
            hz::cb_commit(cb, QB);
            hz::cb_completed(cb, QB);
        }
        // an argument-table entry rewritten while a CB that uses the table is in flight
        "table_pos" | "table_neg" => {
            upload_then_create();
            let cb = hz::submission_id();
            hz::cb_encode(cb, QA);
            hz::table_bind(TAB, cb);
            hz::read(R, cb, PROG, 1);
            hz::cb_commit(cb, QA);
            if name == "table_neg" {
                hz::cb_completed(cb, QA);
            }
            hz::table_update(TAB, 3, R + 1);
            hz::cb_completed(cb, QA);
        }
        // read of a created resource nothing wrote
        "unwritten_pos" => {
            hz::resource_create(R, ResKind::Texture, 4096, false, NONE);
            hz::resource_create(R + 1, ResKind::Texture, 4096, false, NONE);
            hz::cpu_upload(R + 1, 1, 0, 0);
            let _ = read_cb(QA, R, NONE, true);
            let _ = read_cb(QA, R + 1, NONE, true);
        }
        "unwritten_neg" => {
            hz::resource_create(R, ResKind::Texture, 4096, false, NONE);
            hz::cpu_upload(R, 1, 0, 0);
            let _ = read_cb(QA, R, NONE, true);
        }
        // read after a real destroy / after a "kept" destroy (evicted, pooled)
        "destroy_pos" => {
            upload_then_create();
            hz::resource_destroy(R, Reason::Destroyed);
            let _ = read_cb(QA, R, 1, true);
        }
        "destroy_kept_neg" => {
            upload_then_create();
            hz::resource_destroy(R, Reason::Kept);
            let _ = read_cb(QA, R, 1, true);
        }
        "destroy_recreated_neg" => {
            upload_then_create();
            hz::resource_destroy(R, Reason::Destroyed);
            hz::resource_create(R, ResKind::Buffer, 4096, true, NONE);
            hz::cpu_upload(R, 2, 0, 0);
            let _ = read_cb(QA, R, 2, true);
        }
        // upload_decided: a notice (cpu_write) the producer skipped because the content is unchanged is not stale; one it kept the old copy for is.
        // `other` decides a different resource so the trace has the event at all (a producer that emits it somewhere).
        "dec_skipped_neg" | "dec_kept_pos" | "dec_none_pos" | "dec_kept_then_uploaded_neg" => {
            hz::resource_create(R, ResKind::Texture, 4096, false, NONE);
            hz::resource_create(R + 1, ResKind::Texture, 4096, false, NONE);
            hz::cpu_upload(R, 1, 0, 0);
            hz::cpu_upload(R + 1, 1, 0, 0);
            hz::cpu_write(R, 2, 0, 0);
            match name {
                "dec_skipped_neg" => hz::upload_decided(R, 2, Decision::SkippedUnchanged),
                "dec_kept_pos" => hz::upload_decided(R, 2, Decision::KeptOldCopy),
                "dec_kept_then_uploaded_neg" => {
                    hz::upload_decided(R, 2, Decision::Deferred);
                    hz::cpu_write(R, 3, 0, 0);
                    hz::upload_decided(R, 3, Decision::Uploaded);
                }
                _ => hz::upload_decided(R + 1, 1, Decision::Uploaded), // no decision for R
            }
            let _ = read_cb(QA, R, 1, true);
        }
        // backing: the producer copies the source, so a CPU write to the source while the GPU reads is not a hazard
        "backing_copied_neg" | "backing_shared_pos" => {
            warmup();
            hz::resource_create_backed(R, ResKind::Texture, 4096, false, NONE, if name == "backing_copied_neg" { Backing::Copied } else { Backing::Shared });
            hz::cpu_upload(R, 1, 0, 0);
            let _ = read_cb(QA, R, 1, false);
            hz::cpu_write(R, 2, 0, 0);
        }
        // a copy on queue B overwrites a texture that a CB on queue A still reads; the negative makes B wait for A's event
        "gpuow_pos" | "gpuow_neg" | "gpuow_same_queue_neg" => {
            hz::resource_create(R, ResKind::Texture, 4096, false, NONE);
            hz::cpu_upload(R, 1, 0, 0);
            let rd = hz::submission_id();
            hz::cb_encode(rd, QA);
            hz::read(R, rd, PROG, 1);
            hz::cb_commit(rd, QA);
            hz::event_signal(rd, EV, 3, QA);
            let wq = if name == "gpuow_same_queue_neg" { QA } else { QB };
            let w = hz::submission_id();
            hz::cb_encode(w, wq);
            if name == "gpuow_neg" {
                hz::event_wait(w, EV, 3, QB);
            }
            hz::gpu_write(R, w, Write::Copy, 2);
            hz::cb_commit(w, wq);
            hz::cb_completed(rd, QA);
            hz::cb_completed(w, wq);
        }
        // labels: the report names the resource
        "labels" => {
            hz::label(R, "shadow.depth");
            hz::label(PROG, "blur");
            upload_then_create();
            let _ = read_cb(QA, R, 1, false);
            hz::cpu_write(R, 2, 0, 0);
        }
        // 400 reads, to be sampled by the caller (MPK_PROBEJACK_HZ_SAMPLE=read=4)
        "many_reads" => {
            warmup();
            upload_then_create();
            for _ in 0..400 {
                let _ = read_cb(QA, R, 1, true);
            }
        }
        // a ring far too small: hazard events are dropped and the report says so instead of printing a clean count
        "overflow" => {
            upload_then_create();
            for i in 0..2000u64 {
                let _ = read_cb(QA, R, 1, i % 2 == 0);
            }
            hz::cpu_write(R, 2, 0, 0);
        }
        _ => return false,
    }
    true
}

const ALL: &[&str] = &[
    "wwif_pos", "wwif_neg", "rbwo_pos", "rbwo_neg", "rbwo_wait_older", "rbwo_barrier_same_cb", "stale_pos", "stale_neg", "notres_pos", "notres_neg",
    "notres_other_queue", "notres_use_set", "table_pos", "table_neg", "unwritten_pos", "unwritten_neg", "destroy_pos", "destroy_kept_neg",
    "destroy_recreated_neg", "dec_skipped_neg", "dec_kept_pos", "dec_none_pos", "dec_kept_then_uploaded_neg", "backing_copied_neg",
    "backing_shared_pos", "gpuow_pos", "gpuow_neg", "gpuow_same_queue_neg", "labels", "many_reads", "overflow",
];

fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a.len() < 2 || a[1] == "--list" {
        for s in ALL {
            println!("{s}");
        }
        return;
    }
    probejack::init_from_env();
    let ok = run(&a[1]);
    probejack::shutdown();
    if !ok {
        eprintln!("unknown scenario {}", a[1]);
        std::process::exit(2);
    }
}
