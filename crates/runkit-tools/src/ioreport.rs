//! Power, clocks and residency from IOReport, the library `powermetrics` reads too. Apple does not document it, so it is
//! loaded at run time and every step can fail with a reason. One subscription holds only the channels that are used.

use crate::ffi_mac::*;
use std::ffi::{c_int, c_void};

type CopyGroup = unsafe extern "C" fn(CF, CF, u64, u64, u64) -> CF;
type Subscribe = unsafe extern "C" fn(CF, CF, *mut CF, u64, CF) -> CF;
type Samples = unsafe extern "C" fn(CF, CF, CF) -> CF;
type ChText = unsafe extern "C" fn(CF) -> CF;
type ChCount = unsafe extern "C" fn(CF) -> c_int;
type ChAt = unsafe extern "C" fn(CF, c_int) -> i64;
type ChNameAt = unsafe extern "C" fn(CF, c_int) -> CF;

pub const MAX_STATES: usize = 40;

#[derive(Clone, Copy)]
struct Api {
    copy_group: CopyGroup,
    subscribe: Subscribe,
    samples: Samples,
    name: ChText,
    group: ChText,
    unit: ChText,
    states: ChCount,
    residency: ChAt,
    state_name: ChNameAt,
    integer: ChAt,
}

pub struct Channel {
    pub group: String,
    pub name: String,
    pub unit: String,
    /// Names of the states; empty for a plain counter.
    pub states: Vec<String>,
}

pub struct Report {
    api: Api,
    sub: CF,
    chans: CF,
    key: Own,
    pub channels: Vec<Channel>,
}

fn load() -> Result<Api, String> {
    unsafe {
        let lib = libc::dlopen(c"/usr/lib/libIOReport.dylib".as_ptr(), libc::RTLD_LAZY);
        if lib.is_null() || crate::absent("ioreport") {
            return Err("this system has no libIOReport".into());
        }
        macro_rules! f {
            ($n:literal) => {
                sym(lib, $n).ok_or_else(|| format!("libIOReport has no {}", $n.to_str().unwrap_or("?")))?
            };
        }
        Ok(Api {
            copy_group: f!(c"IOReportCopyChannelsInGroup"),
            subscribe: f!(c"IOReportCreateSubscription"),
            samples: f!(c"IOReportCreateSamples"),
            name: f!(c"IOReportChannelGetChannelName"),
            group: f!(c"IOReportChannelGetGroup"),
            unit: f!(c"IOReportChannelGetUnitLabel"),
            states: f!(c"IOReportStateGetCount"),
            residency: f!(c"IOReportStateGetResidency"),
            state_name: f!(c"IOReportStateGetNameForIndex"),
            integer: f!(c"IOReportSimpleGetIntegerValue"),
        })
    }
}

impl Report {
    /// Subscribe to the channels of these (group, subgroup or "") that `want(group, name)` accepts.
    pub fn open(groups: &[(&str, &str)], want: impl Fn(&str, &str) -> bool) -> Result<Report, String> {
        let api = load()?;
        let null = std::ptr::null();
        let key = cfstr("IOReportChannels");
        unsafe {
            let list = Own(CFArrayCreateMutable(null, 0, &kCFTypeArrayCallBacks as *const c_void));
            let mut base = None;
            for (g, s) in groups {
                let gs = cfstr(g);
                let ss = cfstr(s);
                let Some(d) = Own::some((api.copy_group)(gs.0, if s.is_empty() { null } else { ss.0 }, 0, 0, 0)) else { continue };
                let a = get(d.0, &key);
                if is_array(a) {
                    for i in 0..CFArrayGetCount(a) {
                        let c = CFArrayGetValueAtIndex(a, i);
                        if want(g, string((api.name)(c)).trim()) {
                            CFArrayAppendValue(list.0, c);
                        }
                    }
                }
                base.get_or_insert(d);
            }
            let base = base.ok_or("IOReport offers none of the groups of power and clocks")?;
            if CFArrayGetCount(list.0) == 0 {
                return Err("IOReport offers none of the channels of power and clocks".into());
            }
            let ask = Own(CFDictionaryCreateMutableCopy(null, 0, base.0));
            CFDictionarySetValue(ask.0, key.0, list.0);
            let mut chans = null;
            let sub = (api.subscribe)(null, ask.0, &mut chans, 0, null);
            if sub.is_null() || chans.is_null() {
                return Err("IOReport refused the subscription".into());
            }
            let mut r = Report { api, sub, chans, key, channels: Vec::new() };
            let first = r.sample().ok_or("IOReport gave no sample")?;
            let a = get(first.0, &r.key);
            for i in 0..CFArrayGetCount(a) {
                let c = CFArrayGetValueAtIndex(a, i);
                let n = (api.states)(c);
                r.channels.push(Channel {
                    group: string((api.group)(c)),
                    name: string((api.name)(c)).trim().to_string(),
                    unit: string((api.unit)(c)).trim().to_string(),
                    states: (0..n.clamp(0, MAX_STATES as c_int)).map(|k| string((api.state_name)(c, k))).collect(),
                });
            }
            Ok(r)
        }
    }

    pub fn sample(&self) -> Option<Own> {
        let s = Own::some(unsafe { (self.api.samples)(self.sub, self.chans, std::ptr::null()) })?;
        let a = get(s.0, &self.key);
        (is_array(a) && (self.channels.is_empty() || unsafe { CFArrayGetCount(a) } as usize == self.channels.len())).then_some(s)
    }

    /// The plain counter of channel `i`.
    pub fn counter(&self, s: &Own, i: usize) -> u64 {
        unsafe { (self.api.integer)(CFArrayGetValueAtIndex(get(s.0, &self.key), i as isize), 0).max(0) as u64 }
    }
    /// The time in each state of channel `i`, in ticks of the channel.
    pub fn residency(&self, s: &Own, i: usize, out: &mut [u64; MAX_STATES]) {
        unsafe {
            let c = CFArrayGetValueAtIndex(get(s.0, &self.key), i as isize);
            for (k, o) in out.iter_mut().enumerate().take(self.channels[i].states.len()) {
                *o = (self.api.residency)(c, k as c_int).max(0) as u64;
            }
        }
    }
}

/// Joules in one count of an energy channel, by its unit label. An unknown label is no number, not a guess.
pub fn joules(unit: &str) -> Option<f64> {
    match unit {
        "mJ" => Some(1e-3),
        "uJ" | "µJ" => Some(1e-6),
        "nJ" => Some(1e-9),
        "J" => Some(1.0),
        _ => None,
    }
}

pub fn idle_state(name: &str) -> bool {
    matches!(name, "OFF" | "IDLE" | "DOWN")
}

/// Busy share (0 to 1) and mean clock while busy (MHz) from the growth of the time in each state. The clock is `None` when
/// nothing ran, when no clock table fits, or when time
/// was spent in a state that the table does not have (NaN); both are `None` when no time passed at all or a counter fell.
pub fn busy_and_clock(before: &[u64], now: &[u64], idle: &[bool], mhz: Option<&[f64]>) -> (Option<f64>, Option<f64>) {
    let (mut all, mut busy, mut cycles) = (0u64, 0u64, 0f64);
    let mut k = 0;
    for i in 0..idle.len() {
        let Some(d) = crate::procs::grew(before[i], now[i]) else { return (None, None) };
        all += d;
        if !idle[i] {
            busy += d;
            if let Some(m) = mhz.filter(|_| d > 0) {
                cycles += d as f64 * m[k];
            }
            k += 1;
        }
    }
    if all == 0 {
        return (None, None);
    }
    (Some(busy as f64 / all as f64), (busy > 0 && mhz.is_some()).then(|| cycles / busy as f64).filter(|m| m.is_finite()))
}

/// Clocks in MHz from a table of the device tree: pairs of (clock, voltage), the clock in Hz or kHz by chip generation.
pub fn clock_table(raw: &[u8]) -> Vec<f64> {
    raw.chunks_exact(8)
        .map(|c| u32::from_le_bytes([c[0], c[1], c[2], c[3]]) as f64)
        .filter(|&f| f > 0.0)
        .map(|f| if f >= 1e8 { f / 1e6 } else { f / 1e3 })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn share_and_clock() {
        let idle = [true, true, false, false];
        let (b, m) = busy_and_clock(&[0, 0, 0, 0], &[25, 25, 25, 25], &idle, Some(&[1000.0, 3000.0]));
        assert_eq!((b, m), (Some(0.5), Some(2000.0)));
        // nothing ran: busy is a real 0, and there is no clock
        assert_eq!(busy_and_clock(&[0; 4], &[9, 0, 0, 0], &idle, Some(&[1000.0, 3000.0])), (Some(0.0), None));
        // no table: the share stays, the clock is not there
        assert_eq!(busy_and_clock(&[0; 4], &[0, 0, 5, 5], &idle, None), (Some(1.0), None));
        // a state without a clock spoils the mean only when time was spent in it
        let odd = Some(&[1000.0, f64::NAN][..]);
        assert_eq!(busy_and_clock(&[0; 4], &[0, 5, 5, 0], &idle, odd), (Some(0.5), Some(1000.0)));
        assert_eq!(busy_and_clock(&[0; 4], &[0, 0, 5, 5], &idle, odd), (Some(1.0), None));
        // no time passed, or a counter fell
        assert_eq!(busy_and_clock(&[5; 4], &[5; 4], &idle, None), (None, None));
        assert_eq!(busy_and_clock(&[5; 4], &[4, 9, 9, 9], &idle, None), (None, None));
    }

    #[test]
    fn clock_tables_of_both_generations() {
        let t = |v: &[u32]| v.iter().flat_map(|x| x.to_le_bytes()).collect::<Vec<u8>>();
        assert_eq!(clock_table(&t(&[0, 125, 338_000_000, 615, 486_000_000, 645])), [338.0, 486.0]);
        assert_eq!(clock_table(&t(&[1_344_000, 765, 4_608_000, 1100])), [1344.0, 4608.0]);
    }

    #[test]
    fn an_unknown_unit_is_not_guessed() {
        assert_eq!(joules("nJ"), Some(1e-9));
        assert_eq!(joules("events"), None);
    }
}
