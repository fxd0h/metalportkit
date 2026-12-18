// cargo run --release --example glyph_sheet > docs/glyphs.svg
use inputtape_macos::{glyph::glyph, Family, Target};
fn main() {
    let cols = [Target::A, Target::B, Target::X, Target::Y, Target::Lb, Target::Rt, Target::Menu, Target::View, Target::DUp];
    let fams = [Family::Xbox, Family::DualSense, Family::DualShock4, Family::SwitchPro];
    let (cell, left, top) = (64u32, 150u32, 70u32);
    let w = left + cell * cols.len() as u32 + 20;
    let h = top + cell * fams.len() as u32 + 20;
    println!(r#"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-labelledby="t">"#);
    println!(r#"<title id="t">The same nine roles on four controller families: face buttons, bumper, trigger, menu, view, d-pad up</title>"#);
    println!("<style>.bg{{fill:#f6f8fa;stroke:#d0d7de}} text{{font-family:system-ui,sans-serif;font-size:12px;fill:#1f2328}} svg{{color:#1f2328}} .s{{fill:#57606a}}\n@media (prefers-color-scheme:dark){{.bg{{fill:#161b22;stroke:#30363d}} text{{fill:#e6edf3}} .s{{fill:#8b949e}} svg{{color:#e6edf3}}}}</style>");
    println!(r#"<rect class="bg" x="0.5" y="0.5" width="{}" height="{}" rx="8"/>"#, w - 1, h - 1);
    println!(r#"<text x="16" y="26" style="font-size:15px;font-weight:600">One role, four controllers</text>"#);
    println!(r#"<text class="s" x="16" y="44">Names and glyphs from inputtape_macos::glyph; drawn from simple shapes, no console maker artwork.</text>"#);
    for (c, t) in cols.iter().enumerate() {
        println!(r#"<text class="s" x="{}" y="{}" text-anchor="middle">{:?}</text>"#, left + c as u32 * cell + cell / 2, top - 8, t);
    }
    for (r, f) in fams.iter().enumerate() {
        let y = top + r as u32 * cell;
        println!(r#"<text x="16" y="{}">{}</text>"#, y + cell / 2 + 4, f.label());
        for (c, t) in cols.iter().enumerate() {
            let svg = glyph(*f, *t).to_svg(48).replacen("<svg ", &format!(r#"<svg x="{}" y="{}" "#, left + c as u32 * cell + 8, y + 8), 1);
            println!("{svg}");
        }
    }
    println!("</svg>");
}
