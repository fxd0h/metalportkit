# inputtape-macos

For games and ports on macOS: input in three parts that work separately: **which controller is this** (and what its buttons are called and look like), **keyboard and mouse as a virtual gamepad** with rebinding and a settings file, and an optional **wrapper for Apple's GameController framework**.

![The same nine roles drawn for Xbox, DualSense, DualShock 4 and Switch Pro layouts](https://raw.githubusercontent.com/fxd0h/metalportkit/main/docs/inputtape-macos/glyphs.svg)

*Glyphs come from `inputtape-macos::glyph`. They are drawn from simple shapes in this crate; no console maker's icon set is used or needed.*

One of the pieces of [metalportkit](https://github.com/fxd0h/metalportkit), a toolkit for porting graphics programs to Apple Silicon and measuring the result. It works without the rest.

Status 0.1. The core (no dependencies) is tested on macOS / Apple Silicon and has no OS code, so it builds anywhere. The GameController wrapper builds and runs, but has **not been tried with a physical controller**: its tests ran with none connected, so button mapping and `current()` behaviour are unverified on real hardware.

## Controller family, names and glyphs

```rust
use inputtape_macos::{classify, glyph::glyph, Family, Target};
let f = classify("DualSense", "DualSense Wireless Controller");   // the two strings Apple reports
assert_eq!(f, Family::DualSense);
assert_eq!(f.button(Target::A), "Cross");     // roles follow the Xbox layout: A is the bottom face button
let svg = glyph(f, Target::A).to_svg(48);     // a circle with a cross; strokes use currentColor
```

Families: Xbox, DualSense, DualShock 4, Switch Pro, other, none. `Family::button(target)` is the physical name for a role (Cross, L1, ZL, Create, Plus...). On Switch the face buttons are named for their position in the Xbox layout, so the bottom one is "B". `Glyph` carries a shape, a text label and the conventional colour for the family where there is one.

## Keyboard and mouse as a pad

`State::step(&config, dt)` returns a `Pad` (buttons bitmask, two triggers, two sticks). No clock, no OS: a host feeds `press(input, down)`, `mouse_move(dx, dy)`, `wheel(dy)` and a time step, so it is deterministic and easy to test.

- Keys on a stick make a circle, not a square. Opposite keys cancel.
- The mouse drives a stick: sensitivity, invert Y, smoothing time constant, and an inner dead-zone skip that applies only while moving.
- Trigger keys ramp up and down over `ramp_ms` (0 jumps).
- A wheel notch is a short button pulse.
- Rebinding is one input per target: `rebind`, `swap` (with conflict check), `reset_target`, `clear`, `label_of` for a settings screen. Presets: `shooter_binds()` (the default) and `driving_binds()`.
- Key codes are macOS virtual key codes.

### Settings file

```text
# inputtape-macos.settings 1
enabled=1
sens=1.75
invert_y=0
smooth_ms=15
anti_dz=0.1
ramp_ms=60
bind=K13:ls_up
bind=M0:rt
bind=WU:dpad_up
```

`Config::to_text()` writes every field, `Config::from_text()` reads it: a missing key keeps its default, an unknown key is ignored (so an older program can read a newer file), numbers are clamped to sane ranges, and a malformed line is an error that names the line number. `binds=none` means no bindings.

## GameController wrapper (feature `gamecontroller`, macOS only)

```toml
inputtape-macos = { git = "https://github.com/fxd0h/metalportkit", features = ["gamecontroller"] }
```

`gc::controllers()`, `gc::active()` (the one used last, or the first), `gc::read_active()` (its state as the same `Pad` the virtual pad produces, so the two can be merged), `gc::monitor_background(true)`. It polls; call it once per frame. It uses the `objc2-game-controller` bindings and is a fresh implementation, not a copy of anyone's code. The framework fills its list from the main run loop, so a program that never runs one may see no controllers.

## Tests

`cargo test --release` (and `--features gamecontroller`): family recognition from Apple's strings; every family names every role and every glyph is well-formed SVG; PlayStation face buttons are shapes and Xbox are letters; the virtual pad (WASD circle, buttons, mouse sensitivity/invert/smoothing, anti-dead-zone, trigger ramp, wheel pulse, rebinding, swap, presets); settings round trip, clamping, unknown keys, line-numbered errors; the wrapper links and answers consistently with no controller attached.

## Limits

- Glyph art is minimal geometry, not a full icon set. For a game's own look, use `label` and draw your own.
- No keyboard or mouse capture: the host's window provides events (macOS `keyCode`, deltas, wheel).
- The wrapper reads the extended gamepad profile only (no motion, touchpad, haptics, or battery).
- Family detection depends on the strings the OS reports and falls to `Other` for anything it does not know.

## Licence

MIT.
