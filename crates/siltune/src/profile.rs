use std::sync::OnceLock;

const GIB: u64 = 1 << 30;

/// One CPU cluster level as macOS reports it (`hw.perflevelN.*`), fastest first.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Level {
    /// "Performance" and "Efficiency" on M1 to M4; "Super" and "Performance" on M5 Pro and Max.
    pub name: String,
    pub physical: u32,
    pub logical: u32,
}

impl Level {
    pub fn is_efficiency(&self) -> bool {
        self.name.eq_ignore_ascii_case("efficiency")
    }
}

/// Where the numbers came from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Source {
    /// Read from the running machine.
    Measured,
    /// A built-in preset, filled from public specifications. Not measured by this crate, except where the README says so.
    Preset,
    /// A measured or preset profile with some fields replaced.
    Overridden,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Profile {
    pub chip: String,
    /// Fastest cluster first.
    pub levels: Vec<Level>,
    pub logical_cpus: u32,
    /// 0 when it could not be read.
    pub gpu_cores: u32,
    /// Bytes of unified memory.
    pub ram: u64,
    pub source: Source,
}

impl Profile {
    /// Cores of the first cluster: "Super" on M5 Pro and Max, "Performance" on M1 to M4.
    pub fn top_cores(&self) -> u32 {
        self.levels.first().map_or(0, |l| l.physical)
    }

    /// Every core that is not an efficiency core. This is the count to size a pool of latency-sensitive workers
    /// from: on M5 Pro and Max the second cluster is "Performance", not a slow one, so counting only level 0 would
    /// leave most of the fast cores unused.
    pub fn fast_cores(&self) -> u32 {
        self.levels.iter().filter(|l| !l.is_efficiency()).map(|l| l.physical).sum()
    }

    pub fn efficiency_cores(&self) -> u32 {
        self.levels.iter().filter(|l| l.is_efficiency()).map(|l| l.physical).sum()
    }

    pub fn ram_gib(&self) -> u64 {
        self.ram / GIB
    }

    /// A built-in profile by name: `m1`, `m4-pro`, `m5-pro`, `m5-max`.
    pub fn preset(name: &str) -> Option<Profile> {
        let (chip, levels, cpus, gpu, ram_gib): (&str, &[(&str, u32)], u32, u32, u64) = match name {
            "m1" => ("Apple M1", &[("Performance", 4), ("Efficiency", 4)], 8, 8, 16),
            "m4-pro" => ("Apple M4 Pro", &[("Performance", 10), ("Efficiency", 4)], 14, 20, 48),
            "m5-pro" => ("Apple M5 Pro", &[("Super", 5), ("Performance", 10)], 15, 16, 24),
            "m5-max" => ("Apple M5 Max", &[("Super", 6), ("Performance", 12)], 18, 40, 128),
            _ => return None,
        };
        Some(Profile {
            chip: chip.into(),
            levels: levels.iter().map(|&(n, c)| Level { name: n.into(), physical: c, logical: c }).collect(),
            logical_cpus: cpus,
            gpu_cores: gpu,
            ram: ram_gib * GIB,
            source: Source::Preset,
        })
    }

    /// Replace single fields from variables named `<prefix>_<FIELD>`: `TOP`, `PERF`... see below.
    /// Fields: `FAST` (cores in non-efficiency clusters, put in one level), `EFF`, `CPUS`, `GPU_CORES`, `RAM_GIB`.
    /// `get` is your source of variables (`std::env::var(k).ok()` or a map in a test).
    pub fn with_overrides(mut self, prefix: &str, get: &dyn Fn(&str) -> Option<String>) -> Profile {
        let num = |f: &str| get(&format!("{prefix}_{f}")).and_then(|v| v.trim().parse::<u64>().ok());
        let mut changed = false;
        if num("FAST").is_some() || num("EFF").is_some() {
            let fast = num("FAST").map_or(self.fast_cores(), |v| v as u32);
            let eff = num("EFF").map_or(self.efficiency_cores(), |v| v as u32);
            self.levels = vec![Level { name: "Performance".into(), physical: fast, logical: fast }];
            if eff > 0 {
                self.levels.push(Level { name: "Efficiency".into(), physical: eff, logical: eff });
            }
            changed = true;
        }
        if let Some(v) = num("CPUS") { self.logical_cpus = v as u32; changed = true; }
        if let Some(v) = num("GPU_CORES") { self.gpu_cores = v as u32; changed = true; }
        if let Some(v) = num("RAM_GIB") { self.ram = v * GIB; changed = true; }
        if changed {
            self.source = Source::Overridden;
        }
        self
    }

    /// Read this machine. `None` off macOS or when the cluster counts cannot be read.
    #[cfg(target_os = "macos")]
    pub fn measure() -> Option<Profile> {
        use crate::sys::{sysctl_int, sysctl_string};
        let n = sysctl_int("hw.nperflevels")?.clamp(1, 8);
        let mut levels = Vec::new();
        for k in 0..n {
            levels.push(Level {
                name: sysctl_string(&format!("hw.perflevel{k}.name"))?,
                physical: sysctl_int(&format!("hw.perflevel{k}.physicalcpu"))? as u32,
                logical: sysctl_int(&format!("hw.perflevel{k}.logicalcpu"))? as u32,
            });
        }
        Some(Profile {
            chip: sysctl_string("machdep.cpu.brand_string").unwrap_or_default(),
            levels,
            logical_cpus: sysctl_int("hw.logicalcpu").unwrap_or(0) as u32,
            gpu_cores: crate::sys::gpu_core_count().unwrap_or(0),
            ram: sysctl_int("hw.memsize").unwrap_or(0) as u64,
            source: Source::Measured,
        })
    }

    #[cfg(not(target_os = "macos"))]
    pub fn measure() -> Option<Profile> {
        None
    }

    /// The profile of this machine, read once.
    pub fn current() -> Option<&'static Profile> {
        static P: OnceLock<Option<Profile>> = OnceLock::new();
        P.get_or_init(Profile::measure).as_ref()
    }
}

impl std::fmt::Display for Profile {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{} [{:?}]: ", self.chip, self.source)?;
        for l in &self.levels {
            write!(f, "{} {} ", l.name, l.physical)?;
        }
        write!(f, "| {} logical | GPU {} cores | {} GiB", self.logical_cpus, self.gpu_cores, self.ram_gib())
    }
}
