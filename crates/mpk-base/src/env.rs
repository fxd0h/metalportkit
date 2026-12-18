//! Settings of in-process libraries (ARCHITECTURE.md 3.2): a lookup with a prefix chosen by the host, key
//! `<PREFIX>_<KEY>`, plus the one file form allowed in-process, an env file (`KEY=VALUE` lines, `#` comments, the same
//! names as the environment) named by `<PREFIX>_ENV_FILE`. The environment wins over the file.

use std::collections::HashMap;

/// A set of settings under one prefix.
pub struct Settings {
    prefix: String,
    lookup: Box<dyn Fn(&str) -> Option<String> + Send + Sync>,
    file: HashMap<String, String>,
}

impl Settings {
    /// Settings read from the process environment, plus the env file named by `<prefix>_ENV_FILE` if any.
    pub fn from_env_prefix(prefix: &str) -> Settings {
        Settings::from_lookup(prefix, |k| std::env::var(k).ok())
    }

    /// Settings read through `lookup(full_name)` (a test double, or a host with its own source).
    pub fn from_lookup<F>(prefix: &str, lookup: F) -> Settings
    where
        F: Fn(&str) -> Option<String> + Send + Sync + 'static,
    {
        let mut s = Settings { prefix: prefix.to_string(), lookup: Box::new(lookup), file: HashMap::new() };
        if let Some(path) = s.raw(&format!("{prefix}_ENV_FILE")) {
            if let Ok(text) = std::fs::read_to_string(path) {
                s.file = parse_env_file(&text).into_iter().collect();
            }
        }
        s
    }

    fn raw(&self, full: &str) -> Option<String> {
        (self.lookup)(full).or_else(|| self.file.get(full).cloned())
    }

    pub fn prefix(&self) -> &str {
        &self.prefix
    }

    /// The value of `<PREFIX>_<key>`; an empty value counts as unset.
    pub fn get(&self, key: &str) -> Option<String> {
        self.raw(&format!("{}_{}", self.prefix, key)).filter(|v| !v.is_empty())
    }

    /// `1`, `true`, `yes`, `on` are true; `0`, `false`, `no`, `off` are false; anything else (or unset) is `default`.
    pub fn get_bool(&self, key: &str, default: bool) -> bool {
        match self.get(key).as_deref().map(str::to_ascii_lowercase).as_deref() {
            Some("1" | "true" | "yes" | "on") => true,
            Some("0" | "false" | "no" | "off") => false,
            _ => default,
        }
    }

    /// Decimal or `0x` hexadecimal.
    pub fn get_u64(&self, key: &str) -> Option<u64> {
        let v = self.get(key)?;
        match v.strip_prefix("0x").or_else(|| v.strip_prefix("0X")) {
            Some(h) => u64::from_str_radix(h, 16).ok(),
            None => v.parse().ok(),
        }
    }
}

/// One-shot lookup of `<prefix>_<key>` in the environment (no env file).
pub fn lookup(prefix: &str, key: &str) -> Option<String> {
    std::env::var(format!("{prefix}_{key}")).ok().filter(|v| !v.is_empty())
}

/// Parse an env file: `KEY=VALUE` per line, blank lines and lines starting with `#` ignored, an optional `export `
/// prefix, one pair of matching single or double quotes around the value removed. Lines without `=` are ignored.
pub fn parse_env_file(text: &str) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let line = line.strip_prefix("export ").unwrap_or(line);
        let Some((k, v)) = line.split_once('=') else { continue };
        let (k, mut v) = (k.trim(), v.trim());
        if v.len() >= 2 {
            let b = v.as_bytes();
            if (b[0] == b'"' || b[0] == b'\'') && b[b.len() - 1] == b[0] {
                v = &v[1..v.len() - 1];
            }
        }
        if !k.is_empty() {
            out.push((k.to_string(), v.to_string()));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prefix_lookup_and_types() {
        let s = Settings::from_lookup("MPK_X", |k| match k {
            "MPK_X_LEVEL" => Some("2".into()),
            "MPK_X_ON" => Some("yes".into()),
            "MPK_X_MASK" => Some("0xff".into()),
            "MPK_X_EMPTY" => Some(String::new()),
            _ => None,
        });
        assert_eq!(s.get("LEVEL").as_deref(), Some("2"));
        assert_eq!(s.get("EMPTY"), None);
        assert_eq!(s.get("NOPE"), None);
        assert!(s.get_bool("ON", false));
        assert!(!s.get_bool("NOPE", false));
        assert_eq!(s.get_u64("MASK"), Some(255));
        assert_eq!(s.get_u64("LEVEL"), Some(2));
    }

    #[test]
    fn env_file_is_below_the_environment() {
        let base = std::env::var_os("MPK_TEST_DIR")
            .map(std::path::PathBuf::from)
            .unwrap_or_else(|| std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../target/mpk-test"));
        let dir = base.join(format!("mpk-base-env-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let f = dir.join("x.env");
        std::fs::write(&f, "# c\nMPK_X_A=1\nexport MPK_X_B=\"two words\"\nMPK_X_C=file\n").unwrap();
        let fp = f.to_string_lossy().to_string();
        let s = Settings::from_lookup("MPK_X", move |k| match k {
            "MPK_X_ENV_FILE" => Some(fp.clone()),
            "MPK_X_C" => Some("env".into()),
            _ => None,
        });
        assert_eq!(s.get("A").as_deref(), Some("1"));
        assert_eq!(s.get("B").as_deref(), Some("two words"));
        assert_eq!(s.get("C").as_deref(), Some("env"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn parser_edge_cases() {
        let v = parse_env_file("\n#x\nnoequals\n=novalue\nK='q'\nL=a=b\n");
        assert_eq!(v, vec![("K".into(), "q".into()), ("L".into(), "a=b".into())]);
    }
}
