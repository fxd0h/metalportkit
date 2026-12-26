//! How many frames a program made, from its own log, by a regular expression (extended POSIX, of the C library).

use std::ffi::CString;

/// With a group in the expression: the number of the last line that fits. Without: how many lines fit.
pub fn count(log: &str, re: &str) -> Result<f64, String> {
    let c = CString::new(re).map_err(|_| "the expression holds a zero byte".to_string())?;
    let mut lines = 0u64;
    let mut last = None;
    unsafe {
        let mut r: libc::regex_t = std::mem::zeroed();
        if libc::regcomp(&mut r, c.as_ptr(), libc::REG_EXTENDED) != 0 {
            return Err(format!("{re:?} is not a regular expression"));
        }
        let mut group = false;
        for l in log.lines() {
            let Ok(s) = CString::new(l) else { continue };
            let mut m: [libc::regmatch_t; 2] = std::mem::zeroed();
            m[1].rm_so = -1;
            if libc::regexec(&r, s.as_ptr(), 2, m.as_mut_ptr(), 0) == 0 {
                lines += 1;
                if m[1].rm_so >= 0 {
                    group = true;
                    last = l.get(m[1].rm_so as usize..m[1].rm_eo as usize).and_then(|x| x.parse::<f64>().ok()).or(last);
                }
            }
        }
        libc::regfree(&mut r);
        if group {
            return last.filter(|n| *n > 0.0).ok_or_else(|| format!("no line of the log gives a frame number with {re:?}"));
        }
    }
    if lines == 0 {
        return Err(format!("no line of the log fits {re:?}"));
    }
    Ok(lines as f64)
}

#[cfg(test)]
mod tests {
    use super::count;

    #[test]
    fn frames_by_number_or_by_line() {
        let log = "start\nframe 1 ok\nframe 250 ok\nother 999\nframe 600 ok\n";
        assert_eq!(count(log, "^frame ([0-9]+)"), Ok(600.0));
        assert_eq!(count(log, "^frame"), Ok(3.0));
        assert!(count(log, "nothing").is_err());
        assert!(count(log, "(ok)").is_err(), "a group that is no number");
        assert!(count(log, "frame (").is_err());
    }
}
