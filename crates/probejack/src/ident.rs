//! Run identity: what a freshness gate and a switch ledger need to know about this run.
//! Written as `identity-<pid>.json` into `MPK_PROBEJACK_OUT` (init and shutdown) and as `ident.*` lines in the ringtrace header.
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::Mutex;

#[derive(Default)]
struct Ident {
    out: Option<PathBuf>,
    exe: String,
    sha1: String,
    size: u64,
    pid: u32,
    start_unix: u64,
    end_unix: u64,
    switches: BTreeMap<String, String>,
    kv: BTreeMap<String, String>,
    cache_key: String,
    final_drops: Option<u64>,
    open: bool,
}

static I: Mutex<Option<Ident>> = Mutex::new(None);

fn now() -> u64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs())
}

pub(crate) fn init(out: Option<&str>) {
    let mut id = Ident { pid: std::process::id(), start_unix: now(), open: true, ..Default::default() };
    id.out = out.map(PathBuf::from);
    if let Ok(exe) = std::env::current_exe() {
        id.exe = exe.display().to_string();
        id.size = std::fs::metadata(&exe).map_or(0, |m| m.len());
        if crate::setting("IDENT_HASH").is_none_or(|v| v != "0") {
            id.sha1 = crate::sha1_file(&exe).unwrap_or_default();
        }
    }
    if let Some(prefixes) = crate::setting("SWITCH_PREFIX") {
        let ps: Vec<&str> = prefixes.split(',').map(str::trim).filter(|p| !p.is_empty()).collect();
        for (k, v) in std::env::vars() {
            if ps.iter().any(|p| k.starts_with(p)) {
                id.switches.insert(k, v);
            }
        }
    }
    *I.lock().unwrap_or_else(|e| e.into_inner()) = Some(id);
}

pub(crate) fn is_open() -> bool {
    I.lock().unwrap_or_else(|e| e.into_inner()).as_ref().is_some_and(|i| i.open)
}

fn with<F: FnOnce(&mut Ident)>(f: F) {
    let mut g = I.lock().unwrap_or_else(|e| e.into_inner());
    f(g.get_or_insert_with(Ident::default));
}

/// Record a switch (an environment name, or any feature flag) and its value. The freshness gate and the switch
/// ledger check these names.
pub fn set_switch(name: &str, value: &str) {
    with(|i| {
        i.switches.insert(name.to_string(), value.to_string());
    });
}

/// Record the key of the cache this run reads (for example a shader-cache key).
pub fn set_cache_key(key: &str) {
    with(|i| i.cache_key = key.to_string());
    ringtrace::meta("ident.cache_key", key);
}

/// Record any other `key=value` fact about the run (build id, scene name, machine profile).
pub fn set_kv(key: &str, value: &str) {
    with(|i| {
        i.kv.insert(key.to_string(), value.to_string());
    });
}

fn esc(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2);
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o
}

fn map_json(m: &BTreeMap<String, String>) -> String {
    let v: Vec<String> = m.iter().map(|(k, v)| format!("\"{}\":\"{}\"", esc(k), esc(v))).collect();
    format!("{{{}}}", v.join(","))
}

/// The identity as JSON text.
pub(crate) fn json() -> String {
    let g = I.lock().unwrap_or_else(|e| e.into_inner());
    let Some(i) = g.as_ref() else { return "{}".into() };
    let counters: Vec<String> = crate::counters_snapshot().iter().map(|(n, v)| format!("\"{}\":{}", esc(n), v)).collect();
    let sha8 = i.sha1.get(..8).unwrap_or("");
    let drops = i.final_drops.map_or("null".to_string(), |d| d.to_string());
    format!(
        "{{\"format\":\"probejack.identity\",\"version\":1,\"exe\":\"{}\",\"sha1\":\"{}\",\"sha1_8\":\"{}\",\"size\":{},\"pid\":{},\"start_unix\":{},\"end_unix\":{},\"cache_key\":\"{}\",\"switches\":{},\"kv\":{},\"counters\":{{{}}},\"ring_drops\":{}}}\n",
        esc(&i.exe), i.sha1, sha8, i.size, i.pid, i.start_unix, i.end_unix, esc(&i.cache_key), map_json(&i.switches), map_json(&i.kv), counters.join(","), drops
    )
}

fn publish_meta() {
    let g = I.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(i) = g.as_ref() {
        ringtrace::meta("ident.sha1", &i.sha1);
        ringtrace::meta("ident.exe", &i.exe);
        for (k, v) in &i.switches {
            ringtrace::meta(&format!("ident.switch.{k}"), v);
        }
        for (k, v) in &i.kv {
            ringtrace::meta(&format!("ident.kv.{k}"), v);
        }
    }
}

/// Write the identity file now (and the ringtrace header lines the first time). Returns the path written, if any.
/// Call it again after `set_switch` / `set_cache_key` / `set_kv` if they came after init.
pub fn write_identity() -> Option<PathBuf> {
    let (out, pid) = {
        let g = I.lock().unwrap_or_else(|e| e.into_inner());
        let i = g.as_ref()?;
        (i.out.clone()?, i.pid)
    };
    publish_meta();
    let path = out.join(format!("identity-{pid}.json"));
    let tmp = out.join(format!(".identity-{pid}.tmp"));
    std::fs::create_dir_all(&out).ok()?;
    std::fs::write(&tmp, json()).ok()?;
    std::fs::rename(&tmp, &path).ok()?;
    Some(path)
}

pub(crate) fn write_final(drops: u64) {
    with(|i| {
        i.end_unix = now();
        i.final_drops = Some(drops);
        i.open = false;
    });
    write_identity();
}

#[cfg(test)]
mod tests {
    #[test]
    fn json_escapes() {
        assert_eq!(super::esc("a\"b\\c\n\u{1}"), "a\\\"b\\\\c\\n\\u0001");
    }
}
