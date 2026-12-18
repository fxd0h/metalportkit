#![cfg(target_os = "macos")]
use siltune::fanout::Pool;
use siltune::workgroup::Workgroup;
use siltune::*;
use std::sync::atomic::{AtomicUsize, Ordering::*};
use std::sync::Arc;
use std::time::Duration;

#[test]
fn presets_are_consistent() {
    for n in ["m1", "m4-pro", "m5-pro", "m5-max"] {
        let p = Profile::preset(n).unwrap();
        assert_eq!(p.fast_cores() + p.efficiency_cores(), p.logical_cpus, "{n}");
        assert_eq!(p.source, Source::Preset);
    }
    let m5 = Profile::preset("m5-max").unwrap();
    assert_eq!((m5.top_cores(), m5.fast_cores(), m5.efficiency_cores()), (6, 18, 0));
    assert_eq!(Profile::preset("m4-pro").unwrap().fast_cores(), 10);
    assert!(Profile::preset("nope").is_none());
}

#[test]
fn overrides_use_the_hosts_prefix() {
    let get = |k: &str| match k {
        "APP_FAST" => Some("8".to_string()),
        "APP_RAM_GIB" => Some("32".to_string()),
        _ => None,
    };
    let p = Profile::preset("m1").unwrap().with_overrides("APP", &get);
    assert_eq!((p.fast_cores(), p.efficiency_cores(), p.ram_gib(), p.source), (8, 4, 32, Source::Overridden));
    let q = Profile::preset("m1").unwrap().with_overrides("OTHER", &get);
    assert_eq!(q.source, Source::Preset);
}

#[test]
fn measured_profile_is_sane() {
    let p = Profile::current().expect("this machine reports clusters");
    println!("{p}");
    assert!(p.fast_cores() >= 1 && p.logical_cpus >= p.fast_cores());
    assert!(p.ram >= 4 << 30);
    // CI macOS runners are VMs with a paravirtual GPU: no AGXAccelerator core count there.
    let in_vm = std::process::Command::new("sysctl").args(["-n", "kern.hv_vmm_present"]).output()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim() == "1").unwrap_or(false);
    if !in_vm {
        assert!(p.gpu_cores > 0, "AGXAccelerator gpu-core-count");
    }
    assert!(p.chip.starts_with("Apple"));
    assert_eq!(p.source, Source::Measured);
}

#[test]
fn qos_set_and_read_back() {
    let h = qos::spawn("t", qos::Class::Utility, -3, || {
        let before = qos::get();
        qos::set(qos::Class::UserInitiated, 0).unwrap();
        (before, qos::get())
    })
    .unwrap();
    let (before, after) = h.join().unwrap();
    assert_eq!(before, (Some(qos::Class::Utility), -3));
    assert_eq!(after, (Some(qos::Class::UserInitiated), 0));
}

#[test]
fn realtime_policy_accepted() {
    std::thread::spawn(|| {
        qos::set_realtime(10_000_000, 1_000_000, 5_000_000, true).unwrap();
    })
    .join()
    .unwrap();
}

#[test]
fn workgroup_join_start_finish_leave() {
    let Some(wg) = Workgroup::new("siltune-test") else { println!("no interval workgroups on this system"); return };
    let wg = Arc::new(wg);
    let w2 = wg.clone();
    std::thread::spawn(move || {
        let j = w2.join().expect("join");
        w2.start(33_000_000).expect("start");
        w2.finish().expect("finish");
        drop(j);
    })
    .join()
    .unwrap();
}

#[test]
fn fanout_runs_every_item_exactly_once() {
    let pool = Pool::builder().workers(3).build().unwrap();
    for n in [0usize, 1, 2, 7, 1000] {
        let hits: Vec<AtomicUsize> = (0..n).map(|_| AtomicUsize::new(0)).collect();
        pool.run(n, &|i| { hits[i].fetch_add(1, Relaxed); });
        assert!(hits.iter().all(|h| h.load(Relaxed) == 1), "n={n}");
    }
}

#[test]
fn fanout_many_small_jobs_back_to_back_and_after_sleep() {
    let pool = Pool::builder().workers(4).spin(Duration::from_micros(50)).build().unwrap();
    let total = AtomicUsize::new(0);
    for round in 0..2000 {
        pool.run(8, &|_| { total.fetch_add(1, Relaxed); });
        if round % 500 == 0 { std::thread::sleep(Duration::from_millis(2)); }
    }
    assert_eq!(total.load(Relaxed), 16000);
}

#[test]
fn fanout_in_workgroup_with_qos() {
    let group = Workgroup::new("siltune-pool").map(Arc::new);
    let mut b = Pool::builder().workers(2).qos(qos::Class::UserInteractive, 0);
    if let Some(g) = group { b = b.workgroup(g); }
    let pool = b.build().unwrap();
    let n = AtomicUsize::new(0);
    pool.run(100, &|_| { n.fetch_add(1, Relaxed); });
    assert_eq!(n.load(Relaxed), 100);
}

#[test]
fn fanout_panic_is_reported_after_all_done() {
    let pool = Pool::builder().workers(2).build().unwrap();
    let ran = AtomicUsize::new(0);
    let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        pool.run(10, &|i| { ran.fetch_add(1, Relaxed); if i == 3 { panic!("boom") } });
    }));
    assert!(r.is_err());
    assert_eq!(ran.load(Relaxed), 10);
    pool.run(4, &|_| {}); // still usable
}
