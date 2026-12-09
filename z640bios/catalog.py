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


# (name pattern, value pattern or None for any value, why it is dangerous)
_RISKS = [
    (r"^Headless Boot$", r"^Disable$",
     "With Headless Boot disabled the machine may stop during start-up when no "
     "graphics card is fitted. You would need to fit one to get it back."),
    (r"^Apply (Factory|Custom) Defaults and Exit$", r"^Yes$",
     "Resets BIOS settings in bulk. If the defaults turn Headless Boot off, a machine "
     "with no graphics card may not start."),
    (r"^Configure Legacy Support and Secure Boot$", None,
     "Changes how the firmware starts the operating system. An install made for the "
     "other mode will not boot, and with Secure Boot on, unsigned kernel modules "
     "(NVIDIA, out-of-tree drivers) stop loading."),
    (r"Secure Boot keys|^MS UEFI CA key$", None,
     "Changes the Secure Boot key store. The installed boot loader may be refused."),
    (r"^TPM (Clear|Device|State)$", None,
     "Can destroy or hide keys held in the TPM (disk encryption, attestation)."),
    (r"^s?SATA Controller( Mode)?$|^SAS Option ROM$", None,
     "Disks on this controller can disappear or change mode. If the boot disk is one "
     "of them the machine will not boot."),
    (r"^Slot \d+ - ", r"^Disable$",
     "Turns the slot off. Whatever is in it (boot NVMe, network card, GPU) vanishes "
     "at the next boot."),
    (r"^Slot \d+ Bifurcation$", None,
     "A card that does not match the chosen lane split will not be detected."),
    (r"^(UEFI|Legacy) Boot (Order|Options)$", None,
     "A wrong boot order or disabled boot path leaves the machine sitting at a "
     "screen nobody can see."),
    (r"^Network Controller \(AMT\)$|^S5 Wake On LAN$", r"^Disable$",
     "The built-in network port may be your only way into this machine."),
    (r"^Permanent Disable Absolute Persistence Module", r"^Yes$",
     "Permanent. HP documents this as a one-time, irreversible change."),
    (r"^Manufacturing Programming Mode$", r"^Unlock$",
     "Unlocks fields meant for the factory (serial number, feature byte)."),
    (r"^Active Management Technology|^Unconfigure AMT", None,
     "Changes Intel AMT provisioning."),
    (r"^Update BIOS via Network$|^Automatic BIOS Update Setting$", None,
     "Lets the firmware update itself, or stops it. An update can reset settings."),
    (r"^Serial Number$|^Product (Name|Family)$|^SKU Number$|CT Number|MS Digital Marker|"
     r"Feature Byte|Build ID", None,
     "Factory identity field. Licences and HP support tools key on these values."),
    (r"^Clear password jumper$|[Pp]assword", None,
     "Changes how BIOS passwords can be cleared or what they must contain."),
]
_RISKS = [(re.compile(n), re.compile(v) if v else None, why) for n, v, why in _RISKS]


def risk(name, new_value):
    """Why writing new_value to this setting is dangerous, or None."""
    for name_rx, value_rx, why in _RISKS:
        if name_rx.search(name) and (value_rx is None or value_rx.search(str(new_value))):
            return why
    return None


NOTES = {
    "Headless Boot": "Lets the machine finish start-up with no graphics card or monitor. "
                     "Required for a GPU-compute box whose cards have no display outputs.",
    "Virtualization Technology (VT-x)": "Needed for KVM (/dev/kvm) and anything built on it.",
    "Intel VT for Directed I!O (VT-d)": "IOMMU. Needed for PCI passthrough. With it on, the "
                                        "kernel routes device-to-device traffic through the IOMMU.",
    "Power state after power loss": "Set this to power on so the machine comes back by itself "
                                    "after an outage.",
    "S5 Wake On LAN": "Lets a magic packet start the machine from soft-off.",
    "POST Delay (in seconds)": "Only useful with a screen attached. Costs boot time.",
    "Fast Boot": "Skips some hardware checks at start-up.",
    "FAN Idle Mode": "Minimum chassis fan level. More plus signs means a higher floor.",
    "UEFI Boot Order": "First entry is tried first.",
}
