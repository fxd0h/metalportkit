//! Controller families and the names of their buttons.
use crate::virtual_pad::Target;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Default)]
pub enum Family {
    /// No controller.
    #[default]
    None,
    Xbox,
    DualSense,
    DualShock4,
    SwitchPro,
    /// A controller that is none of the above.
    Other,
}

impl Family {
    /// A name for a menu.
    pub fn label(self) -> &'static str {
        match self {
            Family::None => "No controller",
            Family::Xbox => "Xbox controller",
            Family::DualSense => "DualSense (PS5)",
            Family::DualShock4 => "DualShock 4 (PS4)",
            Family::SwitchPro => "Switch Pro controller",
            Family::Other => "Game controller",
        }
    }

    pub fn is_playstation(self) -> bool {
        matches!(self, Family::DualSense | Family::DualShock4)
    }

    /// The name of the physical button that plays the role of `t` on this family. The roles follow the Xbox layout
    /// (A is the bottom face button, B the right one), as most games that take an Xbox-style pad do. On Switch the
    /// face buttons are named for their position in the same layout, so the bottom button is called B.
    pub fn button(self, t: Target) -> &'static str {
        let ps = self.is_playstation();
        let nin = self == Family::SwitchPro;
        let pick = |xbox: &'static str, p: &'static str, n: &'static str| if ps { p } else if nin { n } else { xbox };
        match t {
            Target::A => pick("A", "Cross", "B"),
            Target::B => pick("B", "Circle", "A"),
            Target::X => pick("X", "Square", "Y"),
            Target::Y => pick("Y", "Triangle", "X"),
            Target::Lb => pick("LB", "L1", "L"),
            Target::Rb => pick("RB", "R1", "R"),
            Target::Lt => pick("LT", "L2", "ZL"),
            Target::Rt => pick("RT", "R2", "ZR"),
            Target::Ls => pick("Left stick click", "L3", "Left stick click"),
            Target::Rs => pick("Right stick click", "R3", "Right stick click"),
            Target::Menu => match self {
                Family::DualSense | Family::DualShock4 => "Options",
                Family::SwitchPro => "Plus",
                _ => "Menu",
            },
            Target::View => match self {
                Family::DualSense => "Create",
                Family::DualShock4 => "Share",
                Family::SwitchPro => "Minus",
                _ => "View",
            },
            Target::DUp => "D-pad up",
            Target::DDown => "D-pad down",
            Target::DLeft => "D-pad left",
            Target::DRight => "D-pad right",
            Target::LsUp => "Left stick up",
            Target::LsDown => "Left stick down",
            Target::LsLeft => "Left stick left",
            Target::LsRight => "Left stick right",
            Target::RsUp => "Right stick up",
            Target::RsDown => "Right stick down",
            Target::RsLeft => "Right stick left",
            Target::RsRight => "Right stick right",
        }
    }
}

/// The family from the two strings Apple's GameController reports: `productCategory` and `vendorName`.
/// Matching is case-insensitive on parts of the text, so "DUALSHOCK 4 Wireless Controller" and "DualShock 4" both work.
/// Two empty strings mean no controller.
pub fn classify(product_category: &str, vendor_name: &str) -> Family {
    let c = product_category.to_lowercase();
    let v = vendor_name.to_lowercase();
    let has = |s: &str| c.contains(s) || v.contains(s);
    if has("dualsense") || has("ps5") {
        Family::DualSense
    } else if has("dualshock") || has("ps4") || has("playstation") {
        Family::DualShock4
    } else if has("xbox") {
        Family::Xbox
    } else if has("switch") || has("nintendo") || has("pro controller") {
        Family::SwitchPro
    } else if c.is_empty() && v.is_empty() {
        Family::None
    } else {
        Family::Other
    }
}
