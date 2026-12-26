//! ringctl: the way IN beside ringtrace's way out. A program publishes a table of keys and verbs in a file it maps; senders write
//! commands into a ring there; the program looks at ONE word at each frame border, takes the whole batch and answers each command in a
//! second ring, and as a ringtrace event with the same sequence number. Layout: `include/ringctl.h`.
//!
//! The reader trusts nothing a sender wrote: it uses its own sizes, copies a cell before it looks at it, checks sequence, length and
//! checksum, and takes only words of its own table. A command cannot name a path.

use std::fs::{File, OpenOptions};
use std::io;
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering::*};
use std::sync::Mutex;
use std::time::{Duration, Instant};

pub const MAGIC: u64 = u64::from_le_bytes(*b"RINGCTL1");
pub const VERSION: u32 = 1;
pub const TABLE_AT: usize = 4096;
pub const TABLE_MAX: usize = 61440;
pub const CMD_AT: usize = 65536;
pub const CMD_CELLS: u64 = 64;
pub const CMD_CELL: usize = 512;
pub const ANS_AT: usize = CMD_AT + CMD_CELLS as usize * CMD_CELL;
pub const ANS_CELLS: u64 = 32;
pub const ANS_CELL: usize = 16384;
pub const LEN: usize = ANS_AT + ANS_CELLS as usize * ANS_CELL;
/// Bytes of a cell before its text: stamp, length, padding, checksum.
const CELL_HDR: usize = 24;
pub const CMD_MAX: usize = CMD_CELL - CELL_HDR;
pub const ANS_MAX: usize = ANS_CELL - CELL_HDR;
/// ringtrace id of the event an answer leaves: `a` = seq (low 48 bits) | status << 48 (0 taken, 1 refused), `b` = the frame it acts from.
pub const EVENT: u32 = 0x0010;

// Offsets in the header.
const H_VERSION: usize = 8;
const H_STATE: usize = 12;
const H_PID: usize = 16;
const H_TABLE_LEN: usize = 32;
const H_TAIL: usize = 128;
const H_HEAD: usize = 256;
const H_FRAME: usize = 384;
const H_TICKS: usize = 392;
const ST_READY: u32 = 1;
const ST_CLOSED: u32 = 2;

/// What a key takes.
#[derive(Debug, Clone, PartialEq)]
pub enum Kind {
    Int(i64, i64),
    Float(f64, f64),
    Choice(Vec<&'static str>),
    Text,
    /// Not a key: a command of the program's own; the text is its usage.
    Verb(&'static str),
}

#[derive(Debug, Clone, PartialEq)]
pub struct Key {
    pub name: String,
    pub kind: Kind,
    pub help: String,
}

impl Key {
    pub fn new(name: impl Into<String>, kind: Kind, help: impl Into<String>) -> Key {
        Key { name: name.into(), kind, help: help.into() }
    }
    fn line(&self) -> String {
        let (t, r) = match &self.kind {
            Kind::Int(a, b) => ("int", format!("{a}..{b}")),
            Kind::Float(a, b) => ("float", format!("{a}..{b}")),
            Kind::Choice(c) => ("choice", c.join("|")),
            Kind::Text => ("text", String::new()),
            Kind::Verb(u) => ("verb", (*u).to_owned()),
        };
        format!("{}\t{t}\t{r}\t{}\n", self.name, self.help)
    }
    /// Whether `value` is one this key takes.
    pub fn check(&self, value: &str) -> Result<(), String> {
        let ok = match &self.kind {
            Kind::Int(a, b) => value.parse::<i64>().is_ok_and(|v| v >= *a && v <= *b),
            Kind::Float(a, b) => value.parse::<f64>().is_ok_and(|v| v >= *a && v <= *b),
            Kind::Choice(c) => c.contains(&value),
            Kind::Text => !value.is_empty(),
            Kind::Verb(_) => false,
        };
        if ok { Ok(()) } else { Err(format!("{}={value}: wants {}", self.name, self.line().split('\t').skip(1).take(2).collect::<Vec<_>>().join(" "))) }
    }
}

/// One command, checked against the table.
#[derive(Debug, Clone, PartialEq)]
pub enum Request {
    /// All of them or none.
    Set(Vec<(String, String)>),
    /// Every key when the list is empty (`get all`).
    Get(Vec<String>),
    Verb(String, Vec<String>),
}

/// The words of `text` as a request on `table`, or why not.
pub fn parse(table: &[Key], text: &str) -> Result<Request, String> {
    if text.chars().any(|c| c.is_control()) {
        return Err("control characters".into());
    }
    let mut w = text.split_whitespace();
    let verb = w.next().ok_or("empty command")?;
    let rest: Vec<&str> = w.collect();
    // No paths, whatever the program would do with the word.
    if rest.iter().any(|a| a.contains('/') || a.contains('\\') || a.starts_with('.') && a.parse::<f64>().is_err()) {
        return Err("a command cannot name a path".into());
    }
    let key = |n: &str| table.iter().find(|k| k.name == n && !matches!(k.kind, Kind::Verb(_))).ok_or_else(|| format!("unknown key {n}"));
    match verb {
        "set" => {
            let mut out: Vec<(String, String)> = Vec::new();
            for a in &rest {
                let (n, v) = a.split_once('=').ok_or_else(|| format!("{a}: want KEY=VALUE"))?;
                key(n)?.check(v)?;
                if out.iter().any(|p| p.0 == n) {
                    return Err(format!("{n} twice"));
                }
                out.push((n.to_owned(), v.to_owned()));
            }
            if out.is_empty() { Err("set KEY=VALUE ...".into()) } else { Ok(Request::Set(out)) }
        }
        "get" if rest == ["all"] => Ok(Request::Get(Vec::new())),
        "get" if !rest.is_empty() => rest.iter().map(|n| key(n).map(|k| k.name.clone())).collect::<Result<_, _>>().map(Request::Get),
        "get" => Err("get KEY ... | get all".into()),
        v if table.iter().any(|k| k.name == v && matches!(k.kind, Kind::Verb(_))) => Ok(Request::Verb(v.to_owned(), rest.into_iter().map(str::to_owned).collect())),
        v => Err(format!("unknown command {v}")),
    }
}

/// `s` as a JSON string, with its quotes.
pub fn json_str(s: &str) -> String {
    let mut o = String::from("\"");
    for c in s.chars() {
        match c {
            '"' | '\\' => o.extend(['\\', c]),
            c if c.is_control() => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o + "\""
}

fn check(seq: u64, text: &[u8]) -> u64 {
    seq.to_le_bytes().iter().chain(&(text.len() as u32).to_le_bytes()).chain(text).fold(0xcbf2_9ce4_8422_2325, |h, &b| (h ^ u64::from(b)).wrapping_mul(0x100_0000_01b3))
}

struct Map(*mut u8);
// SAFETY: shared memory, reached through atomics for every word two sides change; cell texts are guarded by stamp and checksum.
unsafe impl Send for Map {}
// SAFETY: as above.
unsafe impl Sync for Map {}

impl Map {
    fn new(f: &File) -> io::Result<Map> {
        // SAFETY: a file of at least LEN bytes, checked by the callers.
        let p = unsafe { libc::mmap(std::ptr::null_mut(), LEN, libc::PROT_READ | libc::PROT_WRITE, libc::MAP_SHARED, f.as_raw_fd(), 0) };
        if p == libc::MAP_FAILED { Err(io::Error::last_os_error()) } else { Ok(Map(p.cast())) }
    }
    fn u64(&self, at: usize) -> &AtomicU64 {
        debug_assert!(at % 8 == 0 && at + 8 <= LEN);
        // SAFETY: inside the mapping and aligned, by the constants.
        unsafe { &*self.0.add(at).cast() }
    }
    fn u32(&self, at: usize) -> &AtomicU32 {
        // SAFETY: as above.
        unsafe { &*self.0.add(at).cast() }
    }
    fn read(&self, at: usize, out: &mut [u8]) {
        assert!(at + out.len() <= LEN);
        // SAFETY: inside the mapping.
        unsafe { std::ptr::copy_nonoverlapping(self.0.add(at), out.as_mut_ptr(), out.len()) }
    }
    fn write(&self, at: usize, bytes: &[u8]) {
        assert!(at + bytes.len() <= LEN);
        // SAFETY: inside the mapping.
        unsafe { std::ptr::copy_nonoverlapping(bytes.as_ptr(), self.0.add(at), bytes.len()) }
    }
    fn put_cell(&self, at: usize, seq: u64, text: &[u8]) {
        self.u64(at).store(0, Release);
        self.u32(at + 8).store(text.len() as u32, Relaxed);
        self.u64(at + 16).store(check(seq, text), Relaxed);
        self.write(at + CELL_HDR, text);
        self.u64(at).store(seq + 1, Release);
    }
    /// The text of the cell, if it is whole and is `seq`'s.
    fn cell(&self, at: usize, seq: u64, max: usize) -> Result<String, &'static str> {
        if self.u64(at).load(Acquire) != seq + 1 {
            return Err("cell not written");
        }
        let len = self.u32(at + 8).load(Relaxed) as usize;
        if len > max {
            return Err("bad length");
        }
        let sum = self.u64(at + 16).load(Relaxed);
        let mut text = vec![0; len];
        self.read(at + CELL_HDR, &mut text);
        if check(seq, &text) != sum {
            return Err("bad checksum (torn write)");
        }
        String::from_utf8(text).map_err(|_| "not UTF-8")
    }
}

impl Drop for Map {
    fn drop(&mut self) {
        // SAFETY: our own mapping.
        unsafe { libc::munmap(self.0.cast(), LEN) };
    }
}

fn cmd_at(seq: u64) -> usize {
    CMD_AT + (seq % CMD_CELLS) as usize * CMD_CELL
}
fn ans_at(seq: u64) -> usize {
    ANS_AT + (seq % ANS_CELLS) as usize * ANS_CELL
}
fn alive(pid: u32) -> bool {
    // SAFETY: signal 0 sends nothing.
    pid != 0 && (unsafe { libc::kill(pid as libc::pid_t, 0) } == 0 || io::Error::last_os_error().raw_os_error() == Some(libc::EPERM))
}

/// The ring file, opened only if it is a plain file of ours that nobody else can read or write.
fn open_ours(path: &Path) -> Result<File, String> {
    let f = OpenOptions::new().read(true).write(true).custom_flags(libc::O_NOFOLLOW).open(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let m = f.metadata().map_err(|e| e.to_string())?;
    // SAFETY: no arguments.
    let me = unsafe { libc::geteuid() };
    if !m.is_file() || m.uid() != me || m.mode() & 0o077 != 0 || m.len() != LEN as u64 {
        return Err(format!("{}: not a command ring of this user (owner, rights 0600, size {LEN})", path.display()));
    }
    Ok(f)
}

/// The program's side.
pub struct Server {
    map: Map,
    head: AtomicU64,
    answers: Mutex<()>,
    pub table: Vec<Key>,
    pub path: PathBuf,
}

impl Server {
    /// Makes the ring at `path`. A file left by a dead program is replaced; one of a live program, or anything that is not a ring of
    /// ours, is left alone and refused.
    pub fn create(path: &Path, table: Vec<Key>) -> Result<Server, String> {
        let text: String = table.iter().map(Key::line).collect();
        if text.len() > TABLE_MAX {
            return Err("key table too long".into());
        }
        if path.symlink_metadata().is_ok() {
            let old = Map::new(&open_ours(path)?).map_err(|e| e.to_string())?;
            let pid = old.u32(H_PID).load(Acquire);
            if old.u64(0).load(Acquire) != MAGIC || pid != std::process::id() && alive(pid) && old.u32(H_STATE).load(Acquire) == ST_READY {
                return Err(format!("{}: in use by process {pid}, or not a ring", path.display()));
            }
            std::fs::remove_file(path).map_err(|e| e.to_string())?;
        }
        let f = OpenOptions::new().read(true).write(true).create_new(true).mode(0o600).open(path).map_err(|e| format!("{}: {e}", path.display()))?;
        f.set_permissions(std::fs::Permissions::from_mode(0o600)).and_then(|()| f.set_len(LEN as u64)).map_err(|e| e.to_string())?;
        let map = Map::new(&f).map_err(|e| e.to_string())?;
        map.write(TABLE_AT, text.as_bytes());
        map.u32(H_TABLE_LEN).store(text.len() as u32, Release);
        map.u32(H_VERSION).store(VERSION, Release);
        map.u32(H_PID).store(std::process::id(), Release);
        map.u32(H_STATE).store(ST_READY, Release);
        map.u64(0).store(MAGIC, Release);
        ringtrace::meta(&format!("schema.{EVENT}"), "ctl|seq_status:u64,acts_from:u64");
        Ok(Server { map, head: AtomicU64::new(0), answers: Mutex::new(()), table, path: path.to_owned() })
    }

    /// Whether commands wait: ONE load.
    #[inline]
    pub fn pending(&self) -> bool {
        self.map.u64(H_TAIL).load(Acquire) != self.head.load(Relaxed)
    }

    /// At a frame border, by one thread: the heartbeat, and every command that waits, checked. A command that cannot be read or is
    /// not in the table comes as its refusal: answer it like the others.
    pub fn frame(&self, frame: u64) -> Vec<(u64, Result<Request, String>)> {
        self.map.u64(H_FRAME).store(frame, Relaxed);
        self.map.u64(H_TICKS).store(ringtrace::ticks(), Relaxed);
        if !self.pending() {
            return Vec::new();
        }
        let tail = self.map.u64(H_TAIL).load(Acquire);
        let mut head = self.head.load(Relaxed);
        // A tail no honest sender makes: start over at it.
        if tail.wrapping_sub(head) > CMD_CELLS {
            head = tail;
        }
        let out = (head..tail).map(|seq| (seq, self.map.cell(cmd_at(seq), seq, CMD_MAX).map_err(str::to_owned).and_then(|t| parse(&self.table, &t)))).collect();
        self.head.store(tail, Relaxed);
        self.map.u64(H_HEAD).store(tail, Release);
        out
    }

    /// The answer to `seq`, given at `frame`; any thread. `Ok`: taken, acting from `.0`, with more JSON members (name, JSON value).
    pub fn answer(&self, seq: u64, frame: u64, result: Result<(u64, Vec<(String, String)>), String>) {
        let (status, acts, mut json) = match &result {
            Ok((from, more)) => (0, *from, format!("{{\"seq\":{seq},\"status\":\"taken\",\"frame\":{frame},\"acts_from\":{from}{}}}", more.iter().map(|(k, v)| format!(",{}:{v}", json_str(k))).collect::<String>())),
            Err(why) => (1, frame, format!("{{\"seq\":{seq},\"status\":\"refused\",\"frame\":{frame},\"why\":{}}}", json_str(why))),
        };
        if json.len() > ANS_MAX {
            json = format!("{{\"seq\":{seq},\"status\":\"refused\",\"frame\":{frame},\"why\":\"answer too long: ask for less\"}}");
        }
        ringtrace::trace!(EVENT, seq & 0xffff_ffff_ffff | (status as u64) << 48, acts);
        let _one = self.answers.lock().unwrap_or_else(|e| e.into_inner());
        self.map.put_cell(ans_at(seq), seq, json.as_bytes());
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        self.map.u32(H_STATE).store(ST_CLOSED, Release);
    }
}

/// What a sender got back.
#[derive(Debug, Clone, PartialEq)]
pub enum Outcome {
    /// The program's JSON line.
    Taken(String),
    Refused(String),
    NoAnswer(String),
}

impl Outcome {
    /// One JSON line.
    pub fn line(&self) -> String {
        match self {
            Outcome::Taken(j) | Outcome::Refused(j) => j.clone(),
            Outcome::NoAnswer(why) => format!("{{\"status\":\"no answer\",\"why\":{}}}", json_str(why)),
        }
    }
    /// 0 taken, 1 refused, 2 no answer.
    pub fn code(&self) -> u8 {
        match self {
            Outcome::Taken(_) => 0,
            Outcome::Refused(_) => 1,
            Outcome::NoAnswer(_) => 2,
        }
    }
}

/// A sender's side. Any number of them.
pub struct Client {
    file: File,
    map: Map,
}

impl Client {
    pub fn open(path: &Path) -> Result<Client, String> {
        let file = open_ours(path)?;
        let map = Map::new(&file).map_err(|e| e.to_string())?;
        if map.u64(0).load(Acquire) != MAGIC || map.u32(H_VERSION).load(Acquire) != VERSION {
            return Err(format!("{}: not a command ring of version {VERSION}", path.display()));
        }
        Ok(Client { file, map })
    }
    /// The program still runs and takes commands.
    pub fn alive(&self) -> bool {
        self.map.u32(H_STATE).load(Acquire) == ST_READY && alive(self.map.u32(H_PID).load(Acquire))
    }
    /// The program's last frame border.
    pub fn frame(&self) -> u64 {
        self.map.u64(H_FRAME).load(Relaxed)
    }
    /// The published keys: `name\ttype\trange\thelp` a line.
    pub fn table(&self) -> String {
        let mut t = vec![0; (self.map.u32(H_TABLE_LEN).load(Acquire) as usize).min(TABLE_MAX)];
        self.map.read(TABLE_AT, &mut t);
        String::from_utf8_lossy(&t).into_owned()
    }
    fn lock(&self, op: libc::c_int) -> bool {
        // SAFETY: our own descriptor.
        unsafe { libc::flock(self.file.as_raw_fd(), op) == 0 }
    }
    /// Puts `text` in the ring: its sequence number. The kernel frees the lock of a sender that dies; the tail moves only after the
    /// cell is whole.
    pub fn post(&self, text: &str) -> Result<u64, Outcome> {
        let no = |why: &str| Outcome::Refused(format!("{{\"status\":\"refused\",\"why\":{}}}", json_str(why)));
        if text.len() > CMD_MAX {
            return Err(no(&format!("command longer than {CMD_MAX} bytes")));
        }
        if !self.alive() {
            return Err(Outcome::NoAnswer("the program is not running".into()));
        }
        let end = Instant::now() + Duration::from_secs(2);
        while !self.lock(libc::LOCK_EX | libc::LOCK_NB) {
            if Instant::now() >= end {
                return Err(Outcome::NoAnswer("another sender holds the ring".into()));
            }
            std::thread::sleep(Duration::from_millis(1));
        }
        let (tail, head) = (self.map.u64(H_TAIL).load(Acquire), self.map.u64(H_HEAD).load(Acquire));
        let out = if tail.wrapping_sub(head) >= CMD_CELLS {
            Err(no("ring full: the program takes no commands"))
        } else {
            self.map.put_cell(cmd_at(tail), tail, text.as_bytes());
            self.map.u64(H_TAIL).store(tail + 1, Release);
            Ok(tail)
        };
        self.lock(libc::LOCK_UN);
        out
    }
    /// The answer to `seq`, waited for `limit` at most, asleep between looks.
    pub fn wait(&self, seq: u64, limit: Duration) -> Outcome {
        let (end, mut nap) = (Instant::now() + limit, Duration::from_millis(1));
        loop {
            if let Ok(j) = self.map.cell(ans_at(seq), seq, ANS_MAX) {
                return if j.contains("\"status\":\"taken\"") { Outcome::Taken(j) } else { Outcome::Refused(j) };
            }
            if self.map.u64(ans_at(seq)).load(Acquire) > seq + 1 {
                return Outcome::NoAnswer(format!("the answer to {seq} was overwritten by later ones"));
            }
            if !self.alive() {
                return Outcome::NoAnswer(format!("the program ended before it answered {seq}"));
            }
            if Instant::now() >= end {
                let taken = self.map.u64(H_HEAD).load(Acquire) > seq;
                return Outcome::NoAnswer(format!("{seq} not answered in {} s: {} (frame {})", limit.as_secs_f64(), if taken { "read by the program, still at it" } else { "not read: no frame border" }, self.frame()));
            }
            std::thread::sleep(nap);
            nap = (nap * 2).min(Duration::from_millis(10));
        }
    }
    pub fn send(&self, text: &str, limit: Duration) -> Outcome {
        match self.post(text) {
            Ok(seq) => self.wait(seq, limit),
            Err(o) => o,
        }
    }
}
