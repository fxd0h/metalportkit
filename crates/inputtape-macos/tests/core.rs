use inputtape_macos::glyph::{glyph, Shape};
use inputtape_macos::*;

#[test]
fn families_are_recognised_from_apples_strings() {
    assert_eq!(classify("DualSense", "DualSense Wireless Controller"), Family::DualSense);
    assert_eq!(classify("DualShock 4", "DUALSHOCK 4 Wireless Controller"), Family::DualShock4);
    assert_eq!(classify("Xbox One", "Xbox Wireless Controller"), Family::Xbox);
    assert_eq!(classify("", "Xbox Series X Controller"), Family::Xbox);
    assert_eq!(classify("Switch Pro Controller", "Pro Controller"), Family::SwitchPro);
    assert_eq!(classify("Generic", "8BitDo"), Family::Other);
    assert_eq!(classify("", ""), Family::None);
}

#[test]
fn button_names_follow_the_family() {
    assert_eq!(Family::DualSense.button(Target::A), "Cross");
    assert_eq!(Family::DualShock4.button(Target::View), "Share");
    assert_eq!(Family::DualSense.button(Target::View), "Create");
    assert_eq!(Family::Xbox.button(Target::Y), "Y");
    assert_eq!(Family::SwitchPro.button(Target::A), "B");
    assert_eq!(Family::SwitchPro.button(Target::Menu), "Plus");
    assert_eq!(Family::DualSense.button(Target::Rt), "R2");
}

#[test]
fn every_family_names_every_target_and_has_a_glyph_svg() {
    for f in [Family::None, Family::Xbox, Family::DualSense, Family::DualShock4, Family::SwitchPro, Family::Other] {
        for t in Target::ALL {
            assert!(!f.button(t).is_empty());
            let g = glyph(f, t);
            let svg = g.to_svg(48);
            assert!(svg.starts_with("<svg ") && svg.ends_with("</svg>"), "{f:?} {t:?}");
            assert_eq!(svg.matches('<').count(), svg.matches('>').count());
        }
    }
}

#[test]
fn playstation_face_buttons_get_shapes_and_xbox_gets_letters() {
    assert_eq!(glyph(Family::DualSense, Target::A).shape, Shape::Cross);
    assert_eq!(glyph(Family::DualShock4, Target::Y).shape, Shape::Triangle);
    assert_eq!(glyph(Family::Xbox, Target::B).shape, Shape::Text("B"));
    assert_eq!(glyph(Family::SwitchPro, Target::Lt).label, "ZL");
    assert_eq!(glyph(Family::Xbox, Target::DLeft).shape, Shape::Arrow(2));
    assert!(glyph(Family::SwitchPro, Target::A).colour.is_none());
}
