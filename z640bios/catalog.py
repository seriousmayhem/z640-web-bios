"""What the tool knows about individual settings: how to group them, which
changes can lock you out of a machine with no screen, which values identify
the machine, and short notes shown next to a setting.

Everything here is keyed on the setting's name, so a firmware revision that
renames a setting simply falls back to the defaults (category "Other", no
warning). The lists were written against an HP Z640, BIOS M60 v02.62.
"""

import re

SYSTEM_INFO = "System information"
OTHER = "Other"

# First match wins. Read-only settings go to SYSTEM_INFO before these apply.
_CATEGORY_RULES = [
    ("Machine identity", r"^Serial Number$|^Product (Name|Family)$|^SKU Number$|CT Number|"
                         r"MS Digital Marker|Feature Byte|Build ID|Asset Tracking|Ownership Tag"),
    ("Boot", r"Boot Order|Boot Options|Fast Boot|Boot Support|PXE|POST Delay|Headless Boot|"
             r"NumLock|Legacy Support|Option ROM Launch|Mini OROM|Factory Recovery|MRC Fast"),
    ("Security", r"[Pp]assword|TPM|Secure Boot|MS UEFI CA|Cover |Absolute|TXT|"
                 r"Data Execution|Manufacturing Programming|System Management Command|"
                 r"password jumper|Capsule"),
    ("Processor and virtualization", r"VT-x|VT-d|Hyper-Threading|Turbo|Active CPU Cores|NUMA|"
                                     r"C1E|HWPM|QPI|Isoc"),
    ("Power, fans and schedule", r"power loss|Power Savings|Runtime Power|Wake On LAN|S4.S5|"
                                 r"FAN|Fan|BIOS Power-On|^(Sun|Mon|Tues|Wednes|Thurs|Fri|Satur)day$|"
                                 r"Blink|Internal Speaker"),
    ("Storage", r"SATA|SAS|NVMe"),
    ("PCI slots", r"^Slot \d|PCIe|^PCI |MMIO|Riser|Expansion Chassis|Thunderbolt|"
                  r"Advanced Error|Early Reset"),
    ("USB and audio", r"USB|xHCI|Azalia|Audio"),
    ("Network and remote management", r"AMT|^ME |Network Controller|IPv4|DNS|Proxy|CIRA|"
                                      r"Platform Event|Remote Assistance|WatchDog|OS Timer|"
                                      r"BIOS Timer|Unconfigure"),
    ("BIOS update and diagnostics", r"Update|Hardware Diagnostics|Force Check|Force HTTP|"
                                    r"Data transfer timeout"),
    ("Maintenance", r"Defaults|Language|Keyboard Layout"),
]
_CATEGORY_RULES = [(name, re.compile(rx)) for name, rx in _CATEGORY_RULES]

# Identity fields are matched first but shown near the end.
CATEGORY_ORDER = ([name for name, _ in _CATEGORY_RULES[1:]]
                  + [OTHER, _CATEGORY_RULES[0][0], SYSTEM_INFO])


def category(name, readonly=False):
    if readonly:
        return SYSTEM_INFO
    for cat, rx in _CATEGORY_RULES:
        if rx.search(name):
            return cat
    return OTHER


# Values that identify one machine or its licences. Masked in the UI until
# revealed, and left out of exports made with redaction.
_SENSITIVE = re.compile(
    r"Serial Number|UUID|MAC Address|MS Digital Marker|Asset Tracking|Ownership Tag|"
    r"CT Number|Feature Byte|Build ID|Upload Server (Username|Password)"
)


def is_sensitive(name):
    return bool(_SENSITIVE.search(name))


# Levels: CRITICAL changes can stop the machine starting, cut the way in to
# a machine with no screen, or cannot be undone. CAUTION is everything else.
CRITICAL = "critical"
CAUTION = "caution"

# (name pattern, value pattern or None for any value, level, why it is dangerous)
_RISKS = [
    (r"^Headless Boot$", r"^Disable$", CRITICAL,
     "With Headless Boot disabled the machine may stop during start-up when no "
     "graphics card is fitted. You would need to fit one to get it back."),
    (r"^Apply (Factory|Custom) Defaults and Exit$", r"^Yes$", CRITICAL,
     "Resets BIOS settings in bulk. If the defaults turn Headless Boot off, a machine "
     "with no graphics card may not start."),
    (r"^Configure Legacy Support and Secure Boot$", None, CRITICAL,
     "Changes how the firmware starts the operating system. An install made for the "
     "other mode will not boot, and with Secure Boot on, unsigned kernel modules "
     "(NVIDIA, out-of-tree drivers) stop loading."),
    (r"^Configure Option ROM Launch Policy$", None, CRITICAL,
     "Boot devices and cards whose start-up ROM is not of the chosen kind may stop being "
     "usable at start-up. If the boot disk's controller is one of them, the machine may "
     "not boot."),
    (r"Secure Boot keys|^MS UEFI CA key$", None, CAUTION,
     "Changes the Secure Boot key store. The installed boot loader may be refused."),
    (r"^TPM Clear$", None, CRITICAL,
     "Destroys the keys held in the TPM (disk encryption, attestation). This cannot be "
     "undone."),
    (r"^TPM (Device|State)$", None, CAUTION,
     "Can hide keys held in the TPM (disk encryption, attestation)."),
    (r"^s?SATA Controller( Mode)?$|^SAS Option ROM$", None, CRITICAL,
     "Disks on this controller can disappear or change mode. If the boot disk is one "
     "of them the machine will not boot."),
    (r"^Slot \d+ - ", r"^Disable$", CRITICAL,
     "Turns the slot off. Whatever is in it (boot NVMe, network card, GPU) vanishes "
     "at the next boot."),
    (r"^Slot \d+ Bifurcation$", None, CAUTION,
     "A card that does not match the chosen lane split will not be detected."),
    (r"^(UEFI|Legacy) Boot (Order|Options)$", None, CRITICAL,
     "A wrong boot order or disabled boot path leaves the machine sitting at a "
     "screen nobody can see."),
    (r"^Network Controller \(AMT\)$", r"^Disable$", CRITICAL,
     "The built-in network port may be your only way into this machine."),
    (r"^S5 Wake On LAN$", r"^Disable$", CAUTION,
     "Without it the machine cannot be started over the network once it is off."),
    (r"^Permanent Disable Absolute Persistence Module", r"^Yes$", CRITICAL,
     "Permanent. HP documents this as a one-time, irreversible change."),
    (r"^Cover Lock$", r"^Lock$", CRITICAL,
     "The case cannot be opened without going through the BIOS. If the machine then "
     "fails to start, the usual way back (fitting a graphics card) is blocked."),
    (r"^Cover Removal Sensor$", r"^(?!Disable$)", CAUTION,
     "The next start after the side panel was off may wait at a prompt nobody can see."),
    (r"^Power state after power loss$", r"^(?!Power On$)", CAUTION,
     "After a power cut the machine may stay off until someone presses its power button."),
    (r"^MMIO Assignment Mode$", r"^32 Bit$", CAUTION,
     "Cards with very large memory windows (compute GPUs) may not be assigned one and "
     "may not initialize."),
    (r"^Remote HP PC Hardware Diagnostics Execute On Next Boot$", r"^Enable$", CAUTION,
     "The next start may run HP's hardware diagnostics instead of the operating system."),
    (r"^Manufacturing Programming Mode$", r"^Unlock$", CAUTION,
     "Unlocks fields meant for the factory (serial number, feature byte)."),
    (r"^Active Management Technology|^Unconfigure AMT", None, CAUTION,
     "Changes Intel AMT provisioning."),
    (r"^Update BIOS via Network$|^Automatic BIOS Update Setting$", None, CAUTION,
     "Lets the firmware update itself, or stops it. An update can reset settings."),
    (r"^Serial Number$|^Product (Name|Family)$|^SKU Number$|CT Number|MS Digital Marker|"
     r"Feature Byte|Build ID", None, CAUTION,
     "Factory identity field. Licenses and HP support tools key on these values."),
    (r"^Clear password jumper$|[Pp]assword", None, CAUTION,
     "Changes how BIOS passwords can be cleared or what they must contain."),
]
_RISKS = [(re.compile(n), re.compile(v) if v else None, level, why)
          for n, v, level, why in _RISKS]


def _match(name, new_value):
    for name_rx, value_rx, level, why in _RISKS:
        if name_rx.search(name) and (value_rx is None or value_rx.search(str(new_value))):
            return level, why
    return None, None


def risk(name, new_value):
    """Why writing new_value to this setting is dangerous, or None."""
    return _match(name, new_value)[1]


def risk_level(name, new_value):
    """CRITICAL, CAUTION, or None when the change carries no warning."""
    return _match(name, new_value)[0]


def worst_level(setting):
    """The gravest warning some value this setting accepts, other than the one
    it holds, would raise: CRITICAL, CAUTION or None. Lets a page mark the
    setting before anyone edits it, and say how grave it is."""
    if setting.get("readonly"):
        return None
    name = setting["name"]
    values = setting.get("possible_values")
    if values:
        levels = {risk_level(name, v) for v in values if v != setting.get("value")}
    else:
        # Free-form values cannot be listed; any rule on the name counts.
        levels = {level for name_rx, _, level, _ in _RISKS if name_rx.search(name)}
    return CRITICAL if CRITICAL in levels else CAUTION if CAUTION in levels else None


def risky(setting):
    return worst_level(setting) is not None


# Advice shown under the name at all times. What a setting *is* lives in
# help.py, behind the info badge.
NOTES = {
    "Headless Boot": "Required for a machine whose only graphics cards have no display outputs.",
    "Virtualization Technology (VT-x)": "Needed for KVM (/dev/kvm) and anything built on it.",
    "Intel VT for Directed I!O (VT-d)": "Needed for PCI passthrough. With it on, the kernel "
                                        "routes device-to-device traffic through the IOMMU.",
    "Power state after power loss": "Set this to Power On so the machine comes back by itself "
                                    "after an outage.",
    "S5 Wake On LAN": "Lets a magic packet start the machine from soft-off.",
    "POST Delay (in seconds)": "Only useful with a screen attached. Costs boot time.",
    "TPM Activation Policy": "With no screen, nobody can answer the prompt.",
}
