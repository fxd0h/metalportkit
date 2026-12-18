//! Glyphs for buttons. The artwork is drawn here from simple shapes (circle, cross, square, triangle, letters) and is
//! released with the crate under its licence; it does not copy any console maker's icon set. Each glyph also has plain text
//! (`label`) for hosts that draw their own.

use crate::family::Family;
use crate::virtual_pad::Target;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Shape {
    Cross,
    Circle,
    Square,
    Triangle,
    /// A letter or short text in a circle: "A", "LB", "ZL".
    Text(&'static str),
    /// An arrow for a direction: 0 up, 1 down, 2 left, 3 right.
    Arrow(u8),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Glyph {
    pub shape: Shape,
    pub label: &'static str,
    /// Which colour a family conventionally gives this button (an `rgb` hex without `#`), if any. PlayStation face buttons
    /// and Xbox face buttons are coloured; the rest are not.
    pub colour: Option<&'static str>,
}

/// The glyph for the role `t` on `family`.
pub fn glyph(family: Family, t: Target) -> Glyph {
    let label = family.button(t);
    let ps = family.is_playstation();
    let (shape, colour) = match (ps, t) {
        (true, Target::A) => (Shape::Cross, Some("6f9ee0")),
        (true, Target::B) => (Shape::Circle, Some("e0575f")),
        (true, Target::X) => (Shape::Square, Some("e08fc0")),
        (true, Target::Y) => (Shape::Triangle, Some("4cb89a")),
        (false, Target::A) if family == Family::Xbox => (Shape::Text("A"), Some("5eb05b")),
        (false, Target::B) if family == Family::Xbox => (Shape::Text("B"), Some("e0575f")),
        (false, Target::X) if family == Family::Xbox => (Shape::Text("X"), Some("4a8fe0")),
        (false, Target::Y) if family == Family::Xbox => (Shape::Text("Y"), Some("e0b73b")),
        (_, Target::DUp | Target::LsUp | Target::RsUp) => (Shape::Arrow(0), None),
        (_, Target::DDown | Target::LsDown | Target::RsDown) => (Shape::Arrow(1), None),
        (_, Target::DLeft | Target::LsLeft | Target::RsLeft) => (Shape::Arrow(2), None),
        (_, Target::DRight | Target::LsRight | Target::RsRight) => (Shape::Arrow(3), None),
        _ => (Shape::Text(short(label)), None),
    };
    Glyph { shape, label, colour }
}

fn short(label: &'static str) -> &'static str {
    match label {
        "Left stick click" => "L3",
        "Right stick click" => "R3",
        "Options" => "OPT",
        "Create" => "CRT",
        "Share" => "SHR",
        "Menu" => "MENU",
        "View" => "VIEW",
        "Plus" => "+",
        "Minus" => "-",
        other => other,
    }
}

impl Glyph {
    /// A square SVG of `size` pixels. Strokes use `currentColor` so the host's text colour applies; a coloured fill
    /// is used where the family has a conventional colour.
    pub fn to_svg(&self, size: u32) -> String {
        let s = size as f32;
        let (c, r) = (s / 2.0, s * 0.44);
        let stroke = (s * 0.07).max(1.0);
        let fill = self.colour.map_or("none".to_string(), |h| format!("#{h}"));
        let body = match self.shape {
            Shape::Circle => format!(r#"<circle cx="{c}" cy="{c}" r="{}" fill="none" stroke="{}" stroke-width="{stroke}"/>"#, r * 0.62, self.stroke_colour()),
            Shape::Cross => {
                let d = r * 0.55;
                format!(r#"<path d="M{} {} L{} {} M{} {} L{} {}" stroke="{}" stroke-width="{stroke}" stroke-linecap="round" fill="none"/>"#, c - d, c - d, c + d, c + d, c + d, c - d, c - d, c + d, self.stroke_colour())
            }
            Shape::Square => {
                let d = r * 0.55;
                format!(r#"<rect x="{}" y="{}" width="{}" height="{}" fill="none" stroke="{}" stroke-width="{stroke}"/>"#, c - d, c - d, 2.0 * d, 2.0 * d, self.stroke_colour())
            }
            Shape::Triangle => {
                let d = r * 0.62;
                format!(r#"<path d="M{} {} L{} {} L{} {} Z" fill="none" stroke="{}" stroke-width="{stroke}" stroke-linejoin="round"/>"#, c, c - d, c + d, c + d * 0.8, c - d, c + d * 0.8, self.stroke_colour())
            }
            Shape::Text(t) => format!(
                r#"<text x="{c}" y="{}" text-anchor="middle" font-family="system-ui, sans-serif" font-size="{}" font-weight="600" fill="currentColor">{}</text>"#,
                c + s * 0.12, s * if t.len() > 2 { 0.26 } else { 0.38 }, esc(t)
            ),
            Shape::Arrow(dir) => {
                let d = r * 0.5;
                let (dx, dy) = match dir { 0 => (0.0, -1.0), 1 => (0.0, 1.0), 2 => (-1.0, 0.0), _ => (1.0, 0.0) };
                let (px, py) = (-dy, dx);
                format!(r#"<path d="M{} {} L{} {} L{} {}" fill="none" stroke="currentColor" stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round"/>"#,
                    c + dx * d + px * d, c + dy * d + py * d, c + dx * d * 1.6, c + dy * d * 1.6, c + dx * d - px * d, c + dy * d - py * d)
            }
        };
        format!(r#"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="{size}" height="{size}"><circle cx="{c}" cy="{c}" r="{r}" fill="{fill}" fill-opacity="0.25" stroke="currentColor" stroke-width="{stroke}"/>{body}</svg>"#)
    }

    fn stroke_colour(&self) -> String {
        self.colour.map_or("currentColor".to_string(), |h| format!("#{h}"))
    }
}

fn esc(s: &str) -> String {
    s.replace('&', "&amp;").replace('<', "&lt;")
}
