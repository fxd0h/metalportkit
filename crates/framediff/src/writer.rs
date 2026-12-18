use crate::digest::{digest, Digest};
use crate::json;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};

/// Pixel formats of a recorded target. The names in the file are the lowercase forms returned by [`Format::name`].
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u32)]
pub enum Format {
    R8 = 0,
    Rg8 = 1,
    Rgba8 = 2,
    Bgra8 = 3,
    R16F = 4,
    Rgba16F = 5,
    R32F = 6,
    Rgba32F = 7,
}

impl Format {
    pub fn name(self) -> &'static str {
        ["r8", "rg8", "rgba8", "bgra8", "r16f", "rgba16f", "r32f", "rgba32f"][self as usize]
    }
    pub fn bytes_per_pixel(self) -> usize {
        [1, 2, 4, 4, 2, 8, 4, 16][self as usize]
    }
    pub fn from_name(n: &str) -> Option<Format> {
        use Format::*;
        Some(match n {
            "r8" => R8,
            "rg8" => Rg8,
            "rgba8" => Rgba8,
            "bgra8" => Bgra8,
            "r16f" => R16F,
            "rgba16f" => Rgba16F,
            "r32f" => R32F,
            "rgba32f" => Rgba32F,
            _ => return None,
        })
    }
    pub fn from_u32(v: u32) -> Option<Format> {
        use Format::*;
        [R8, Rg8, Rgba8, Bgra8, R16F, Rgba16F, R32F, Rgba32F].get(v as usize).copied()
    }
}

/// One recorded run: a directory. Create it with [`Run::create`], add frames, call [`Run::finish`].
pub struct Run {
    dir: PathBuf,
    producer: String,
    meta: Vec<(String, String)>,
    frames: u64,
}

fn safe(name: &str) -> String {
    name.chars().map(|c| if c.is_ascii_alphanumeric() || c == '-' || c == '_' || c == '.' { c } else { '_' }).collect()
}

impl Run {
    /// Creates `dir` (and parents). An existing `framediff.json` there is an error: a run is not overwritten.
    pub fn create(dir: impl AsRef<Path>, producer: &str) -> io::Result<Run> {
        let dir = dir.as_ref().to_path_buf();
        if dir.join("framediff.json").exists() {
            return Err(io::Error::new(io::ErrorKind::AlreadyExists, format!("{}: a run already exists here", dir.display())));
        }
        fs::create_dir_all(dir.join("frames"))?;
        fs::create_dir_all(dir.join("images"))?;
        Ok(Run { dir, producer: producer.to_string(), meta: Vec::new(), frames: 0 })
    }

    /// A free-form key/value stored in `framediff.json` (scene name, build id, machine description...).
    pub fn meta(&mut self, key: &str, value: &str) {
        self.meta.push((key.to_string(), value.to_string()));
    }

    pub fn dir(&self) -> &Path {
        &self.dir
    }

    /// Starts frame number `n` (any number; they are compared by number). Finish it with [`FrameWriter::finish`].
    pub fn frame(&mut self, n: u64) -> io::Result<FrameWriter<'_>> {
        Ok(FrameWriter { run: self, n, label: None, passes: Vec::new() })
    }

    /// Writes `framediff.json`. Until this is called the directory is not a valid run.
    pub fn finish(self) -> io::Result<()> {
        let mut s = String::from("{\"format\":\"framediff\",\"version\":3,\"producer\":");
        json::string(&mut s, &self.producer);
        s.push_str(&format!(",\"frames\":{},\"meta\":{{", self.frames));
        for (i, (k, v)) in self.meta.iter().enumerate() {
            if i > 0 {
                s.push(',');
            }
            json::string(&mut s, k);
            s.push(':');
            json::string(&mut s, v);
        }
        s.push_str("}}\n");
        let tmp = self.dir.join("framediff.json.tmp");
        fs::File::create(&tmp)?.write_all(s.as_bytes())?;
        fs::rename(tmp, self.dir.join("framediff.json"))
    }
}

pub struct FrameWriter<'a> {
    run: &'a mut Run,
    n: u64,
    label: Option<String>,
    passes: Vec<String>,
}

impl<'a> FrameWriter<'a> {
    /// An optional label for the frame (a scene or step name).
    pub fn label(&mut self, label: &str) {
        self.label = Some(label.to_string());
    }

    /// Starts a pass. Passes appear in the file in the order they are ended.
    pub fn pass<'f>(&'f mut self, name: &str) -> PassWriter<'f, 'a> {
        let index = self.passes.len();
        PassWriter { frame: self, index, name: name.to_string(), gpu_ms: None, program: None, verdict: None, targets: Vec::new(), buffers: Vec::new() }
    }

    /// Writes `frames/<n>.json` and counts the frame.
    pub fn finish(self) -> io::Result<()> {
        let mut s = format!("{{\"frame\":{}", self.n);
        if let Some(l) = &self.label {
            s.push_str(",\"label\":");
            json::string(&mut s, l);
        }
        s.push_str(",\"passes\":[");
        s.push_str(&self.passes.join(","));
        s.push_str("]}\n");
        fs::write(self.run.dir.join("frames").join(format!("{:06}.json", self.n)), s)?;
        self.run.frames += 1;
        Ok(())
    }
}

pub struct PassWriter<'f, 'a> {
    frame: &'f mut FrameWriter<'a>,
    index: usize,
    name: String,
    gpu_ms: Option<f64>,
    program: Option<String>,
    verdict: Option<String>,
    targets: Vec<String>,
    buffers: Vec<String>,
}

impl PassWriter<'_, '_> {
    /// GPU time of the pass in milliseconds (for example from command buffer timestamps).
    pub fn gpu_ms(&mut self, ms: f64) -> &mut Self {
        self.gpu_ms = Some(ms);
        self
    }
    /// An identifier of the shader program or pipeline the pass ran (any string you can reproduce between runs).
    pub fn program(&mut self, id: &str) -> &mut Self {
        self.program = Some(id.to_string());
        self
    }
    /// An oracle verdict for the pass, by convention `MATCH`, `APPROX`, `MISMATCH` or your own word.
    pub fn verdict(&mut self, v: &str) -> &mut Self {
        self.verdict = Some(v.to_string());
        self
    }

    /// Records a render target or image. `data` holds `height` rows of `row_bytes` bytes (`row_bytes >= width *
    /// bytes_per_pixel`). The pixels are written to `images/` as they are.
    pub fn target(&mut self, name: &str, format: Format, width: u32, height: u32, row_bytes: usize, data: &[u8]) -> io::Result<()> {
        let min_row = width as usize * format.bytes_per_pixel();
        if row_bytes < min_row || data.len() < row_bytes * height as usize {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "target: row_bytes or data too small for width, height and format"));
        }
        let file = format!("images/{:06}-{:02}-{}.raw", self.frame.n, self.index, safe(name));
        fs::write(self.frame.run.dir.join(&file), &data[..row_bytes * height as usize])?;
        let mut s = String::from("{\"name\":");
        json::string(&mut s, name);
        s.push_str(&format!(",\"format\":\"{}\",\"width\":{width},\"height\":{height},\"row_bytes\":{row_bytes},\"file\":", format.name()));
        json::string(&mut s, &file);
        s.push_str(&format!(",\"digest\":\"{}\"}}", digest(&data[..row_bytes * height as usize]).hex()));
        self.targets.push(s);
        Ok(())
    }

    /// Records the digest of `data`, a range of a buffer starting at `offset` (a byte offset or any address you use).
    pub fn buffer(&mut self, name: &str, offset: u64, data: &[u8]) {
        self.buffer_digest(name, offset, data.len() as u64, digest(data));
    }

    /// Records a range whose digest you computed yourself (see `framediff::Hasher` for incremental use).
    pub fn buffer_digest(&mut self, name: &str, offset: u64, length: u64, d: Digest) {
        let mut s = String::from("{\"name\":");
        json::string(&mut s, name);
        s.push_str(&format!(",\"offset\":{offset},\"length\":{length},\"digest\":\"{}\"}}", d.hex()));
        self.buffers.push(s);
    }

    /// Ends the pass and adds it to the frame.
    pub fn end(self) {
        let mut s = String::from("{\"name\":");
        json::string(&mut s, &self.name);
        s.push_str(&format!(",\"index\":{}", self.index));
        if let Some(ms) = self.gpu_ms {
            s.push_str(",\"gpu_ms\":");
            json::number(&mut s, ms);
        }
        if let Some(p) = &self.program {
            s.push_str(",\"program\":");
            json::string(&mut s, p);
        }
        if let Some(v) = &self.verdict {
            s.push_str(",\"verdict\":");
            json::string(&mut s, v);
        }
        s.push_str(",\"targets\":[");
        s.push_str(&self.targets.join(","));
        s.push_str("],\"buffers\":[");
        s.push_str(&self.buffers.join(","));
        s.push_str("]}");
        self.frame.passes.push(s);
    }
}
