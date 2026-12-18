//! Name tables: a name becomes a small index once (cold, under a lock); call sites then cache the index.
use std::collections::HashMap;
use std::sync::Mutex;

#[derive(Default)]
struct Tables {
    by_name: [HashMap<String, u32>; 6],
    names: [Vec<String>; 6],
}

static T: Mutex<Option<Tables>> = Mutex::new(None);

/// Index of `name` in table `kind` (see [`crate::kind`]), adding it on first use and sending it to the collector
/// (the reader gets the last 48 bytes of a long name). Counters past index 255 share the last slot's drop.
pub fn intern(kind: u8, name: &str) -> u32 {
    let k = (kind as usize).min(5);
    let mut g = T.lock().unwrap_or_else(|e| e.into_inner());
    let t = g.get_or_insert_with(Tables::default);
    if let Some(&i) = t.by_name[k].get(name) {
        return i;
    }
    let i = t.names[k].len() as u32;
    t.names[k].push(name.to_string());
    t.by_name[k].insert(name.to_string(), i);
    drop(g);
    if kind == crate::kind::COUNTER {
        crate::note_counter(i.min(crate::MAX_COUNTERS as u32 - 1));
    }
    ringtrace::emit_str(kind, i, name);
    i
}

pub(crate) fn find(kind: u8, name: &str) -> Option<u32> {
    let g = T.lock().unwrap_or_else(|e| e.into_inner());
    g.as_ref()?.by_name.get(kind as usize)?.get(name).copied()
}

/// The name behind an index, if any.
pub fn name_of(kind: u8, idx: u32) -> Option<String> {
    let g = T.lock().unwrap_or_else(|e| e.into_inner());
    g.as_ref()?.names.get(kind as usize)?.get(idx as usize).cloned()
}
