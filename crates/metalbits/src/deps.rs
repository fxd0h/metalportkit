//! Pass dependency graph from what each pass can reach in memory.
//!
//! A frame is a list of passes (encoders). The simple way to order them is a chain: every pass waits for the one
//! before it. If you know which memory ranges and which resources each pass reads and writes, most of those waits are
//! not needed. [`deps_for`] gives each pass the smallest set of earlier passes it must wait for: every earlier pass
//! it has a read-after-write, write-after-write or write-after-read hazard with, minus the ones it already reaches
//! through another wait (transitive reduction). On Metal 3 each wait becomes an `MTLFence` (`updateFence` in the
//! earlier encoder, `waitForFence` in the later one); on Metal 4 a barrier between stages.
//!
//! A pass you cannot describe is [`Access::everything`]: it waits for every pass before it and every pass after it
//! waits for it. A pass that orders itself some other way (for example a library that tracks its own hazards) is
//! [`Access::untracked`]: no waits in either direction.
//!
//! [`check`] is the safety net: given the waits that were actually encoded, it lists the hazardous pairs whose later
//! pass does not reach the earlier one through them. Run it in tests and in a debug mode of your renderer.
//!
//! Address space: a range is `[start, end)` in whatever `u64` space you choose (a GPU virtual address, an offset
//! into one big heap, a buffer id times 2^32 plus offset). Whole resources that are not addressed (textures) use
//! [`resource_key`] to get a one-unit range in a reserved half of the space (top bit set), so keep your addresses
//! below 2^63.

/// Top bit of the `u64` space: ranges made by [`resource_key`] live here, apart from address ranges.
pub const RESOURCE_SPACE: u64 = 1 << 63;

/// A one-unit range naming a whole resource by id (for example a texture). Two passes touching the same id conflict.
pub fn resource_key(id: u64) -> (u64, u64) {
    let k = (id & !RESOURCE_SPACE) | RESOURCE_SPACE;
    (k, k + 1)
}

/// What one pass reads and writes.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Access {
    pub reads: Vec<(u64, u64)>,
    pub writes: Vec<(u64, u64)>,
    /// Cannot be described: ordered against every other tracked pass.
    pub all: bool,
    /// Outside the order: no waits, waited for by none.
    pub untracked: bool,
}

impl Access {
    pub fn everything() -> Access {
        Access { all: true, ..Access::default() }
    }
    pub fn untracked() -> Access {
        Access { untracked: true, ..Access::default() }
    }
    /// Reads `len` units at `at` (ignored when `len` is 0).
    pub fn read(&mut self, at: u64, len: u64) -> &mut Self {
        if len > 0 {
            self.reads.push((at, at.saturating_add(len)));
        }
        self
    }
    pub fn write(&mut self, at: u64, len: u64) -> &mut Self {
        if len > 0 {
            self.writes.push((at, at.saturating_add(len)));
        }
        self
    }
    pub fn read_resource(&mut self, id: u64) -> &mut Self {
        self.reads.push(resource_key(id));
        self
    }
    pub fn write_resource(&mut self, id: u64) -> &mut Self {
        self.writes.push(resource_key(id));
        self
    }
    /// Adds what `o` touches (for a pass made of several dispatches).
    pub fn merge(&mut self, o: &Access) {
        self.all |= o.all;
        self.reads.extend_from_slice(&o.reads);
        self.writes.extend_from_slice(&o.writes);
    }
    /// Sorts and merges the ranges. Call once per pass before [`deps_for`], [`check`] or [`hazard`].
    pub fn normalize(&mut self) {
        norm(&mut self.reads);
        norm(&mut self.writes);
    }
}

fn norm(v: &mut Vec<(u64, u64)>) {
    if v.len() < 2 {
        return;
    }
    v.sort_unstable();
    let mut out: Vec<(u64, u64)> = Vec::with_capacity(v.len());
    for &(a, b) in v.iter() {
        match out.last_mut() {
            Some(l) if a <= l.1 => l.1 = l.1.max(b),
            _ => out.push((a, b)),
        }
    }
    *v = out;
}

/// Whether two sorted, merged range lists overlap.
fn overlap(a: &[(u64, u64)], b: &[(u64, u64)]) -> bool {
    let (mut i, mut j) = (0, 0);
    while i < a.len() && j < b.len() {
        if a[i].1 <= b[j].0 {
            i += 1;
        } else if b[j].1 <= a[i].0 {
            j += 1;
        } else {
            return true;
        }
    }
    false
}

/// Whether `later` must run after `earlier` (both normalized).
pub fn hazard(earlier: &Access, later: &Access) -> bool {
    if earlier.untracked || later.untracked {
        return false;
    }
    if earlier.all || later.all {
        return true;
    }
    overlap(&earlier.writes, &later.reads) || overlap(&earlier.writes, &later.writes) || overlap(&earlier.reads, &later.writes)
}

#[derive(Clone)]
struct Bits(Vec<u64>);
impl Bits {
    fn new(n: usize) -> Bits {
        Bits(vec![0; n.div_ceil(64)])
    }
    fn set(&mut self, i: usize) {
        self.0[i / 64] |= 1 << (i % 64);
    }
    fn get(&self, i: usize) -> bool {
        self.0[i / 64] >> (i % 64) & 1 == 1
    }
    fn or(&mut self, o: &Bits) {
        for (a, b) in self.0.iter_mut().zip(&o.0) {
            *a |= *b;
        }
    }
}

/// For each pass, the earlier passes it must wait for: its hazards, transitively reduced. `acc` must be normalized.
/// Cost: O(n^2) hazard tests in the worst case, but a pass stops testing a pass it already reaches.
pub fn deps_for(acc: &[Access]) -> Vec<Vec<usize>> {
    let n = acc.len();
    let mut anc: Vec<Bits> = Vec::with_capacity(n);
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        let mut reach = Bits::new(n);
        let mut d = Vec::new();
        if !acc[i].untracked {
            for j in (0..i).rev() {
                if reach.get(j) || !hazard(&acc[j], &acc[i]) {
                    continue;
                }
                d.push(j);
                reach.set(j);
                reach.or(&anc[j]);
            }
        }
        d.reverse();
        anc.push(reach);
        out.push(d);
    }
    out
}

/// The serial chain (every pass waits for the one before it), for comparison and as the fallback.
pub fn chain(n: usize) -> Vec<Vec<usize>> {
    (0..n).map(|i| if i == 0 { vec![] } else { vec![i - 1] }).collect()
}

/// The hazard checker. `waits[i]` is what pass `i` actually waited for. Returns the hazardous pairs
/// `(earlier, later)` where the later pass does not reach the earlier one through the waits (empty = correct).
pub fn check(acc: &[Access], waits: &[Vec<usize>]) -> Vec<(usize, usize)> {
    let n = acc.len();
    let mut anc: Vec<Bits> = Vec::with_capacity(n);
    let mut bad = Vec::new();
    for i in 0..n {
        let mut reach = Bits::new(n);
        for &j in waits.get(i).map_or(&[][..], |w| &w[..]) {
            if j < i {
                reach.set(j);
                reach.or(&anc[j]);
            }
        }
        for j in 0..i {
            if !reach.get(j) && hazard(&acc[j], &acc[i]) {
                bad.push((j, i));
            }
        }
        anc.push(reach);
    }
    bad
}

/// The longest chain of waits, in passes: a bound on how little the GPU can overlap.
pub fn critical_path(waits: &[Vec<usize>]) -> usize {
    let mut depth = vec![0usize; waits.len()];
    for i in 0..waits.len() {
        depth[i] = 1 + waits[i].iter().filter(|&&j| j < i).map(|&j| depth[j]).max().unwrap_or(0);
    }
    depth.into_iter().max().unwrap_or(0)
}

/// Passes grouped by depth: everything in one group can run at the same time. `result[k]` are the passes whose
/// longest wait chain has `k` waits before them.
pub fn levels(waits: &[Vec<usize>]) -> Vec<Vec<usize>> {
    let mut depth = vec![0usize; waits.len()];
    for i in 0..waits.len() {
        depth[i] = waits[i].iter().filter(|&&j| j < i).map(|&j| depth[j] + 1).max().unwrap_or(0);
    }
    let mut out: Vec<Vec<usize>> = vec![Vec::new(); depth.iter().max().map_or(0, |m| m + 1)];
    for (i, d) in depth.into_iter().enumerate() {
        out[d].push(i);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn acc(r: &[(u64, u64)], w: &[(u64, u64)]) -> Access {
        let mut a = Access { reads: r.to_vec(), writes: w.to_vec(), ..Access::default() };
        a.normalize();
        a
    }

    #[test]
    fn independent_chains_do_not_wait_for_each_other() {
        // Two chains over blocks A (0..10) and B (100..110), interleaved a0 b0 a1 b1.
        let a = |r, w| acc(&[(r, r + 10)], &[(w, w + 10)]);
        let v = vec![a(0, 10), a(100, 110), a(10, 0), a(110, 100)];
        let d = deps_for(&v);
        assert_eq!(d, vec![vec![], vec![], vec![0], vec![1]]);
        assert!(check(&v, &d).is_empty());
        assert_eq!(critical_path(&d), 2);
        assert_eq!(levels(&d), vec![vec![0, 1], vec![2, 3]]);
        // The serial chain is also correct but 4 deep.
        assert!(check(&v, &chain(4)).is_empty());
        assert_eq!(critical_path(&chain(4)), 4);
    }

    #[test]
    fn the_three_hazards_and_nothing_else() {
        let w = acc(&[], &[(0, 8)]);
        let r = acc(&[(0, 8)], &[]);
        let r2 = acc(&[(4, 12)], &[]);
        assert!(hazard(&w, &r), "read after write");
        assert!(hazard(&w, &w), "write after write");
        assert!(hazard(&r, &w), "write after read");
        assert!(!hazard(&r, &r2), "read after read is free");
        assert!(!hazard(&w, &acc(&[(8, 16)], &[(8, 16)])), "ranges are half open: touching is not overlapping");
    }

    #[test]
    fn transitive_reduction_drops_waits_already_implied() {
        // 0 writes X; 1 reads X writes Y; 2 reads X and Y: it waits only for 1 (1 already waited for 0).
        let v = vec![acc(&[], &[(0, 4)]), acc(&[(0, 4)], &[(10, 14)]), acc(&[(0, 4), (10, 14)], &[(20, 24)])];
        let d = deps_for(&v);
        assert_eq!(d, vec![vec![], vec![0], vec![1]]);
    }

    #[test]
    fn everything_and_untracked_passes() {
        let mut v = vec![acc(&[], &[(0, 4)]), Access::everything(), acc(&[], &[(50, 54)]), Access::untracked(), acc(&[(0, 4)], &[])];
        for a in &mut v {
            a.normalize();
        }
        let d = deps_for(&v);
        assert_eq!(d[1], vec![0], "an undescribed pass waits for everything before it");
        assert_eq!(d[2], vec![1], "and everything after it waits for it");
        assert!(d[3].is_empty(), "untracked: no waits");
        assert_eq!(d[4], vec![1], "untracked is invisible to later passes; the nearest hazard is the undescribed one");
        assert!(check(&v, &d).is_empty());
    }

    #[test]
    fn resources_by_id_conflict_only_with_the_same_id() {
        let mut a = Access::default();
        a.write_resource(7);
        let mut b = Access::default();
        b.read_resource(7);
        let mut c = Access::default();
        c.read_resource(8);
        let mut addr = Access::default();
        addr.read(7, 1); // the address 7 is not resource 7
        for x in [&mut a, &mut b, &mut c, &mut addr] {
            x.normalize();
        }
        assert!(hazard(&a, &b));
        assert!(!hazard(&a, &c));
        assert!(!hazard(&a, &addr));
    }

    #[test]
    fn check_finds_a_missing_wait_and_accepts_an_indirect_one() {
        let v = vec![acc(&[], &[(0, 4)]), acc(&[(0, 4)], &[(4, 8)]), acc(&[(4, 8)], &[(0, 4)])];
        // Pass 2 reads what 1 wrote and overwrites what 0 wrote and 1 read: waiting for 1 alone covers 0 through 1.
        assert!(check(&v, &[vec![], vec![0], vec![1]]).is_empty());
        assert_eq!(check(&v, &[vec![], vec![], vec![1]]), vec![(0, 1), (0, 2)], "1 does not wait for 0, so 2 does not reach it either");
        assert_eq!(check(&v, &[vec![], vec![0], vec![]]), vec![(0, 2), (1, 2)]);
    }

    /// Random frames: the reduced waits pass the checker, are never more than the serial chain's, and agree with a
    /// brute-force closure computed another way.
    #[test]
    fn random_frames_match_a_brute_force_closure() {
        let mut s = 0x9e3779b97f4a7c15u64;
        let mut rnd = move |m: u64| {
            s ^= s << 13;
            s ^= s >> 7;
            s ^= s << 17;
            s % m
        };
        for round in 0..300 {
            let n = 1 + rnd(24) as usize;
            let mut v: Vec<Access> = (0..n)
                .map(|_| {
                    let mut a = Access::default();
                    for _ in 0..rnd(3) {
                        a.read(rnd(40), 1 + rnd(6));
                    }
                    for _ in 0..rnd(3) {
                        a.write(rnd(40), 1 + rnd(6));
                    }
                    match rnd(20) {
                        0 => a.all = true,
                        1 => a.untracked = true,
                        _ => {}
                    }
                    a.normalize();
                    a
                })
                .collect();
            let d = deps_for(&v);
            assert!(check(&v, &d).is_empty(), "round {round}");
            // Brute force: edges = all hazard pairs; closure by repeated relaxation; reduced waits must have the same closure.
            let closure = |w: &dyn Fn(usize) -> Vec<usize>| -> Vec<Vec<bool>> {
                let mut c = vec![vec![false; n]; n];
                for i in 0..n {
                    for j in w(i) {
                        c[i][j] = true;
                    }
                    for j in 0..i {
                        if c[i][j] {
                            for k in 0..j {
                                if c[j][k] {
                                    c[i][k] = true;
                                }
                            }
                        }
                    }
                }
                // second sweep for chains found late
                for i in 0..n {
                    for j in 0..i {
                        if c[i][j] {
                            for k in 0..j {
                                if c[j][k] {
                                    c[i][k] = true;
                                }
                            }
                        }
                    }
                }
                c
            };
            let full = closure(&|i| (0..i).filter(|&j| hazard(&v[j], &v[i])).collect());
            let red = closure(&|i| d[i].clone());
            assert_eq!(full, red, "round {round}: same ordering, fewer edges");
            let edges: usize = d.iter().map(|x| x.len()).sum();
            let all_edges: usize = (0..n).map(|i| (0..i).filter(|&j| hazard(&v[j], &v[i])).count()).sum();
            assert!(edges <= all_edges);
            v.clear();
        }
    }
}
