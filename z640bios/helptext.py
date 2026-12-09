"""A plain-language explanation of each setting, shown behind the info badge.

HP publishes no reference for the Z640's settings as the firmware names them.
These texts come from HP's Computer Setup chapters for this and related
workstations, from Intel's documentation of the underlying features, and
from running the machine. Where no description could be found the text says
so (UNDOCUMENTED) instead of guessing with a straight face.

Keys are the names the driver uses ("!" where the BIOS has "/"). PATTERNS
cover the families that repeat (slots, ports, weekdays).
"""

import re

UNDOCUMENTED = " HP does not document this setting; this reading comes from its name."

_FW_NET = (" This is the firmware's own network setup, used for BIOS updates over the network "
           "and remote diagnostics. It has no effect on the operating system.")
_DIAG = (" Part of Remote HP PC Hardware Diagnostics, where the firmware downloads HP's hardware "
         "tests, runs them without an operating system and uploads the result.")
_PW_RULE = " Applies when a BIOS Setup or Power-On password is created or changed."
_SCHEDULE = (" Part of BIOS Power-On, which switches the machine on by itself at the set time "
             "on the enabled days.")
_IDENTITY = " Written at the factory. Normally changed only after a system board replacement."

HELP = {
    # ---- Boot ----------------------------------------------------------------
    "Configure Legacy Support and Secure Boot":
        "How the firmware starts an operating system. Legacy support lets old BIOS-style "
        "(MBR) boot loaders run. Secure Boot starts only boot loaders signed with a trusted "
        "key. The two cannot be on together.",
    "Configure Option ROM Launch Policy":
        "Which kind of start-up driver is run from add-in cards: BIOS-style (legacy) ROMs, "
        "UEFI drivers, or UEFI for everything except the graphics card. A card is usable "
        "before the operating system starts (to boot from it, say) only if it carries a ROM "
        "of the chosen kind.",
    "Factory Recovery Boot Support":
        "Lets the machine start HP's recovery partition from the system disk (F11 at "
        "start-up). Does nothing if the disk has no HP recovery partition.",
    "Fast Boot":
        "Skips some hardware checks and device set-up so the machine starts sooner. Turn it "
        "off when hardware is not being detected.",
    "Headless Boot":
        "With this on, the firmware carries on starting when it finds no graphics card, "
        "instead of stopping with a graphics error. Off from the factory.",
    "Legacy Boot Options":
        "Master switch for starting from BIOS-style (non-UEFI) devices. Has an effect only "
        "while legacy support is enabled.",
    "Legacy Boot Order":
        "The order in which BIOS-style boot devices are tried. Empty when legacy boot has "
        "nothing to offer.",
    "MRC Fast Path on Cold Boot":
        "MRC is Intel's memory reference code, which works out memory timings at start-up. "
        "The fast path reuses the timings saved from the last boot, so a start from power-off "
        "is quicker." + UNDOCUMENTED,
    "Mini OROM Display":
        "Shows or hides the messages that cards' option ROMs print during start-up, such as "
        "RAID and network banners. Only matters with a screen attached." + UNDOCUMENTED,
    "NumLock on at boot": "Whether the keyboard's Num Lock is on when the machine starts.",
    "Optical Media Boot Support": "Allows starting from a CD, DVD or Blu-ray drive.",
    "USB Media Boot Support": "Allows starting from a USB stick or USB disk.",
    "PXE Internal NIC boot":
        "Lets the built-in network port start the machine from a network boot server (PXE).",
    "POST Delay (in seconds)":
        "Adds a pause at the start-up screen, giving time to read messages or press a key "
        "such as F10.",
    "UEFI Boot Options":
        "Master switch for starting from UEFI devices. With it off only legacy boot is left.",
    "UEFI Boot Order":
        "The order in which UEFI boot devices are tried. Each entry gives the kind of device, "
        "where it is connected and its number there.",

    # ---- Security --------------------------------------------------------------
    "Are spaces allowed in Administrator and User passwords?":
        "Whether a BIOS password may contain spaces." + _PW_RULE,
    "At least one lower case character is required in Administrator and User passwords":
        "Requires a lower-case letter in BIOS passwords." + _PW_RULE,
    "At least one number is required in Administrator and User passwords":
        "Requires a digit in BIOS passwords." + _PW_RULE,
    "At least one symbol is required in Administrator and User passwords":
        "Requires a symbol in BIOS passwords." + _PW_RULE,
    "At least one upper case character is required in Administrator and User passwords":
        "Requires an upper-case letter in BIOS passwords." + _PW_RULE,
    "Password Minimum Length": "Shortest BIOS password the firmware accepts." + _PW_RULE,
    "Clear Secure Boot keys":
        "Removes the Secure Boot keys at the next start, leaving Secure Boot in setup mode so "
        "that you can enrol your own. A one-time action.",
    "Reset Secure Boot keys to factory defaults":
        "Puts back the Secure Boot keys the machine shipped with at the next start. A "
        "one-time action.",
    "Clear password jumper":
        "The system board has a jumper that clears BIOS passwords. Honor: the jumper works. "
        "Ignore: it does not, so a forgotten password cannot be cleared that way.",
    "Cover Lock":
        "Controls the electric side-panel lock, an optional part. Lock stops the case being "
        "opened.",
    "Cover Removal Sensor":
        "Uses the optional side-panel sensor. Notify User shows a message at the next start "
        "after the panel was removed. Setup Password also asks for the BIOS Setup Password "
        "before continuing. With no screen, such a prompt may hold up the start.",
    "Data Execution Prevention":
        "The processor's no-execute protection, which stops code running from memory marked "
        "as data. Operating systems expect it on.",
    "Intel TXT(LT) Support":
        "Intel Trusted Execution Technology: lets software verify that the firmware and "
        "hypervisor started in a known state. Needs the TPM, VT-x and VT-d.",
    "MS UEFI CA key":
        "Whether Secure Boot trusts Microsoft's third-party UEFI key. That key signs the "
        "boot loader of most Linux distributions and the UEFI drivers on many cards. With it "
        "disabled only Windows' own key is trusted.",
    "Ready to disable MS UEFI CA Key":
        "The firmware's own check of whether anything fitted still depends on the Microsoft "
        "third-party UEFI key." + UNDOCUMENTED,
    "Manufacturing Programming Mode":
        "Lock protects the factory fields (serial number, feature byte, build ID). Unlock "
        "lets HP's service tools rewrite them, as is done after a board replacement.",
    "Password prompt on F9 F11 & F12":
        "When a BIOS password is set, asks for it before the boot menu (F9), recovery (F11) "
        "and network boot (F12).",
    "Permanent Disable Absolute Persistence Module Set Once":
        "Absolute Persistence is anti-theft tracking built into the firmware, which can "
        "reinstall its agent into the operating system. Yes switches it off for good. It "
        "cannot be undone.",
    "Absolute Persistence Module Current State":
        "Whether the Absolute anti-theft tracking in the firmware has been activated.",
    "Prompt for Admin password on Capsule Update":
        "Asks for the BIOS Setup Password before installing a BIOS update delivered as a UEFI "
        "capsule, the kind fwupd and Windows Update use.",
    "Remote HP PC Hardware Diagnostics Upload Server Password":
        "Password for the server that receives diagnostic results." + _DIAG,
    "System Management Command":
        "Lets HP service staff reset security during a repair: BIOS passwords are cleared and "
        "the Security settings go back to their defaults. Disable to refuse that command.",
    "TPM Activation Policy":
        "What happens when the operating system asks to enable, disable or clear the TPM. "
        "'Allow user to reject' asks someone at the keyboard during start-up. 'No prompts' "
        "applies the request without asking.",
    "TPM Clear":
        "Erases the TPM at the next start. Every key held in it is lost, including disk "
        "encryption keys sealed to it.",
    "TPM Device":
        "Hidden makes the TPM invisible to the operating system. Available shows it.",
    "TPM State": "Turns the TPM on or off without erasing it.",
    "TPM Specification Version": "The TPM standard the fitted chip follows.",
    "Admin Password Present": "Whether a BIOS Setup (administrator) password is set.",
    "Power-On Password Present":
        "Whether a Power-On password is set. One would stop an unattended start.",

    # ---- Processor and virtualization --------------------------------------------
    "Active CPU Cores Per Processor":
        "Limits how many cores of each processor are used. For software licensed by core, or "
        "for fault-finding.",
    "Enable CPU HWPM":
        "Hardware power management (Intel HWP). Autonomous lets the processor pick its own "
        "frequency. Disable leaves that to the operating system.",
    "Enhanced Halt State (C1E)":
        "When every core is idle the processor also drops its voltage and frequency. Saves "
        "power at idle at the cost of a slightly slower wake-up.",
    "Intel Hyper-Threading Technology":
        "Presents each core as two logical processors. Helps most parallel work. Sometimes "
        "turned off for latency-sensitive jobs or as a side-channel precaution.",
    "Intel VT for Directed I!O (VT-d)":
        "The IOMMU: hardware that controls which memory each device may reach. Required to "
        "hand a PCI device to a virtual machine.",
    "Virtualization Technology (VT-x)":
        "Processor support for running virtual machines at full speed. Off from the factory.",
    "Isoc Mode":
        "Isochronous mode gives time-critical traffic, such as audio, guaranteed latency "
        "inside the chipset." + UNDOCUMENTED,
    "Non-Uniform Memory Access (NUMA)":
        "Tells the operating system which memory belongs to which processor, so it can keep "
        "programs near their memory. Matters only with two processors fitted.",
    "QPI Snoop Mode":
        "How the processors check each other's caches before reading memory. Early Snoop has "
        "the lowest latency. Home Snoop gives more memory throughput under heavy two-"
        "processor load. Cluster On Die splits each processor into two NUMA nodes. Directory "
        "With OSB is an adaptive mix. Makes little difference with one processor.",
    "Turbo Mode":
        "Lets cores run above the rated frequency while power and temperature allow.",

    # ---- Power, fans and schedule ---------------------------------------------------
    "BIOS Power-On Hour": "Hour of the day, 0 to 23." + _SCHEDULE,
    "BIOS Power-On Minute": "Minute of the hour." + _SCHEDULE,
    "FAN Idle Mode":
        "Lowest level the chassis fans may fall to. Each plus sign raises the floor one step. "
        "A higher floor is louder and keeps passively cooled cards cooler at idle.",
    "Front Chassis Fan Min Speed Percentage":
        "Lowest speed for the front chassis fans, as a percentage of full speed.",
    "Rear Chassis Fan Min Speed Percentage":
        "Lowest speed for the rear chassis fan, as a percentage of full speed.",
    "Idle Power Savings":
        "Extended lets the operating system put an idle processor into deeper low-power "
        "states. Normal keeps it in shallower ones, which wake faster.",
    "Internal Speaker": "The small speaker inside the case.",
    "Power state after power loss":
        "What the machine does when mains power returns after a cut: switch on, stay off, or "
        "go back to whichever it was.",
    "Runtime Power Management":
        "Lets the operating system lower processor voltage and frequency when the load is "
        "light.",
    "S4!S5 Max Power Savings":
        "Cuts standby power to the minimum while the machine is off or hibernating. Power is "
        "removed from the wake-up circuits, so Wake On LAN and scheduled power-on stop "
        "working.",
    "S5 Wake On LAN":
        "Whether a network wake-up packet may switch the machine on from off, and whether it "
        "then starts from the network or from its disk.",
    "Unique Blink States":
        "Makes the power light blink a different pattern for each sleep state, so they can be "
        "told apart.",

    # ---- Storage ---------------------------------------------------------------------
    "NVMe Write Endurance Masking":
        "Stops the start-up warning shown when an NVMe drive reports that its rated write "
        "endurance is used up.",
    "SAS Option ROM":
        "Runs the start-up ROM of a SAS controller, which is needed to boot from its disks.",
    "SATA Controller":
        "Turns the chipset's main SATA controller on or off. The chipset has two: this one "
        "and the secondary 'sSATA'.",
    "sSATA Controller": "Turns the chipset's secondary SATA controller on or off.",
    "SATA Controller Mode":
        "How the main SATA controller presents itself. AHCI is the usual choice for Linux. "
        "RAID enables Intel's firmware RAID. IDE is for very old operating systems.",
    "sSATA Controller Mode":
        "How the secondary SATA controller presents itself. AHCI is the usual choice for "
        "Linux. RAID enables Intel's firmware RAID. IDE is for very old operating systems.",

    # ---- PCI slots -------------------------------------------------------------------
    "Advanced Error Control":
        "Relates to PCI Express Advanced Error Reporting, the detailed error logging of "
        "PCIe links." + UNDOCUMENTED,
    "Early Reset Delay":
        "Appears to hold cards in reset a little longer at power-on. People on HP's forum "
        "report enabling it for cards that are not detected from a cold start."
        + UNDOCUMENTED,
    "PCIe Training Reset":
        "Appears to reset and retry a PCIe link that failed to come up. People on HP's forum "
        "report enabling it for cards that are not detected." + UNDOCUMENTED,
    "Expansion Chassis Compatibility Mode":
        "For use with an external PCI Express expansion chassis." + UNDOCUMENTED,
    "MMIO Assignment Mode":
        "Where the firmware places the memory windows of PCI devices. 64 Bit allows them "
        "above 4 GB, which cards with very large windows need (compute GPUs with 16 GB or "
        "more). 32 Bit keeps everything below 4 GB for old ROMs and operating systems.",
    "PCI Latency Timer":
        "How long a card in the conventional PCI slot may hold the bus before giving way. "
        "No effect on PCI Express cards.",
    "PCI SERR# Generation":
        "Lets conventional PCI cards raise a system error signal. Disabling it quiets an old "
        "card that raises false errors.",
    "PCI VGA Palette Snooping":
        "Compatibility switch for very old video capture and overlay cards. Leave off.",
    "PCIe ACS":
        "Access Control Services. Forces traffic between cards up through the processor "
        "where the IOMMU can police it, and lets each card be handed to a virtual machine "
        "separately. With it on, direct card-to-card transfers may be blocked or re-routed.",
    "PCIe Performance Mode": "A PCI Express tuning switch." + UNDOCUMENTED,
    "Riser Isolation":
        "Probably concerns the riser board that carries the second processor."
        + UNDOCUMENTED,
    "Thunderbolt Mode":
        "Security level for the optional Thunderbolt card. Legacy Mode connects anything. "
        "Unique ID asks before a new device connects. One Time Saved Key also verifies a "
        "saved key. DP++ Only allows displays and nothing else.",

    # ---- USB and audio ---------------------------------------------------------------
    "Azalia HD Audio": "The built-in sound chip.",
    "Front USB Ports": "Switches all front USB ports on or off together.",
    "Rear USB Ports": "Switches all rear USB ports on or off together.",
    "Internal USB Ports": "Switches all USB headers inside the case on or off together.",
    "USB Configure":
        "HP does not document this setting and we have not found out what it does. Leave it "
        "as it is.",
    "xHCI Controller":
        "The USB 3.0 controller. With it off, the USB 3.0 ports lose their USB 3.0 speed.",

    # ---- Network and remote management -------------------------------------------------
    "Active Management Technology (AMT)":
        "Intel's out-of-band management, reached through the built-in network port even "
        "when the machine is off. On this machine it can switch power and give a serial "
        "console, but not a remote screen, because that needs Intel graphics.",
    "AMT CIRA Timeout":
        "How long AMT waits when it calls out to a management server (Client Initiated "
        "Remote Access).",
    "DNS Addresses": "DNS servers the firmware uses when DNS is set to Manual." + _FW_NET,
    "DNS Configuration": "Whether the firmware gets its DNS servers from DHCP." + _FW_NET,
    "IPv4 Address": "Fixed address the firmware uses when IPv4 is set to Manual." + _FW_NET,
    "IPv4 Configuration": "Whether the firmware gets its address from DHCP." + _FW_NET,
    "IPv4 Gateway": "Gateway the firmware uses when IPv4 is set to Manual." + _FW_NET,
    "IPv4 Subnet Mask": "Subnet mask the firmware uses when IPv4 is set to Manual." + _FW_NET,
    "Proxy Address": "HTTP proxy the firmware uses when Use Proxy is on." + _FW_NET,
    "Use Proxy": "Sends the firmware's downloads through an HTTP proxy." + _FW_NET,
    "Hide Unconfigure ME Confirmation Prompt":
        "Skips the question asked at start-up when AMT is being unconfigured. With no screen "
        "nobody can answer that question.",
    "ME WatchDog Timer":
        "A watchdog in the Management Engine that a management console can use to notice a "
        "hung start-up or operating system. The two timers below set how long it waits.",
    "OS Timer": "Minutes the Management Engine watchdog waits for the operating system.",
    "BIOS Timer": "Minutes the Management Engine watchdog waits for the firmware to start.",
    "Network Controller (AMT)":
        "The built-in network port. It is also the port AMT uses.",
    "Network Controller(AMT) Option ROM Download":
        "Loads the network boot (PXE) ROM of the built-in network port at start-up. Needed "
        "only to start from the network.",
    "Platform Event Trap (PET) Progress":
        "Has AMT send start-up progress alerts to a management console.",
    "Remote Assistance Process":
        "AMT's call-for-help feature, where a person at the machine asks a management "
        "server to connect during start-up.",
    "Unconfigure AMT on next boot":
        "Returns AMT to its unconfigured factory state at the next start. A one-time action.",
    "ME Firmware Mode": "State of Intel's Management Engine firmware.",
    "ME Firmware Version": "Version of Intel's Management Engine firmware.",
    "Integrated MAC Address 1": "Hardware address of the built-in network port.",

    # ---- BIOS update and diagnostics -----------------------------------------------------
    "Automatic BIOS Update Setting":
        "Whether the firmware installs BIOS updates it finds by itself, asks first, or does "
        "nothing. With no screen, 'let user decide' leaves a question nobody sees.",
    "Automatically Check for Updates": "How often the firmware looks for a BIOS update.",
    "Data transfer timeout":
        "How long the firmware waits on a network transfer before giving up. HP does not "
        "state the unit.",
    "Force Check on Reboot":
        "Makes the firmware look for a BIOS update at the next start. A one-time action.",
    "Force HTTP no-cache":
        "Asks proxies not to serve cached copies when the firmware downloads an update.",
    "Update Address": "Server to fetch BIOS updates from when Update Source is Custom.",
    "Update BIOS via Network":
        "Allows the firmware to fetch and install BIOS updates over the network by itself, "
        "with no operating system involved.",
    "Update Source": "Fetch BIOS updates from HP or from your own server.",
    "Remote HP PC Hardware Diagnostics Custom Client Download Url":
        "Where to fetch the diagnostics from, when a custom download address is in use."
        + _DIAG,
    "Remote HP PC Hardware Diagnostics Custom Client Upload Url":
        "Where to send the results." + _DIAG,
    "Remote HP PC Hardware Diagnostics Execute On Next Boot":
        "Runs the diagnostics once at the next start." + _DIAG,
    "Remote HP PC Hardware Diagnostics Is Smtp Url":
        "Says that the upload address is a mail server, not a web server." + _DIAG,
    "Remote HP PC Hardware Diagnostics Last Execution Status":
        "Result code of the last run." + _DIAG,
    "Remote HP PC Hardware Diagnostics Last Execution Time Stamp":
        "When the diagnostics last ran." + _DIAG,
    "Remote HP PC Hardware Diagnostics Scheduled Execution Enabled":
        "Runs the diagnostics on a schedule." + _DIAG,
    "Remote HP PC Hardware Diagnostics Scheduled Execution Frequency":
        "How often the scheduled run happens." + _DIAG,
    "Remote HP PC Hardware Diagnostics Upload Server Username":
        "User name for the server that receives the results." + _DIAG,
    "Remote HP PC Hardware Diagnostics Use Custom Download Url":
        "Fetch the diagnostics from your own server, not from HP." + _DIAG,

    # ---- Maintenance ---------------------------------------------------------------------
    "Apply Custom Defaults and Exit":
        "Loads the settings saved earlier with Save Custom Defaults, all at once.",
    "Apply Factory Defaults and Exit":
        "Puts every setting back to HP's factory value, all at once.",
    "Save Custom Defaults":
        "Stores the current settings inside the firmware as your own set of defaults.",
    "Select Keyboard Layout": "Keyboard layout used in the F10 setup screens.",
    "Select Language": "Language of the F10 setup screens and start-up messages.",

    # ---- Machine identity ------------------------------------------------------------------
    "Asset Tracking Number": "A free-text asset tag for your own inventory.",
    "Ownership Tag": "A free-text line shown at start-up to mark who owns the machine.",
    "Enter Build ID": "HP's code for the factory software build." + _IDENTITY,
    "Enter Feature Byte":
        "A coded list of the options the machine was built with. HP's tools and the Windows "
        "licence check read it." + _IDENTITY,
    "MS Digital Marker":
        "The Windows licence record stored in the firmware, which activates a preinstalled "
        "Windows." + _IDENTITY,
    "Product Family": "HP's internal product family code." + _IDENTITY,
    "Product Name": "The model name reported to the operating system." + _IDENTITY,
    "SKU Number": "HP's product number for this configuration." + _IDENTITY,
    "Serial Number": "The machine's serial number." + _IDENTITY,
    "System Board CT Number": "The system board's own tracking number." + _IDENTITY,
    "Universally Unique Identifier (UUID)":
        "An identifier unique to this machine, used by deployment and inventory software.",

    # ---- System information ------------------------------------------------------------------
    "Boot Block Date":
        "Date of the boot block, the protected part of the BIOS that starts first and can "
        "recover a failed update.",
    "Memory Size": "Total memory fitted, with its type and speed.",
    "Reference Code Revision": "Version of Intel's processor and memory start-up code.",
    "SBRevID": "Revision of the chipset.",
    "System BIOS Version": "BIOS family, version and release date.",
    "System Board ID": "HP's code for the system board model. The Z640's is 212A.",
}

# (pattern, text). Groups from the match can be used as {0}, {1}.
PATTERNS = [
    (r"^(Sun|Mon|Tues|Wednes|Thurs|Fri|Satur)day$",
     "Switch the machine on by itself on {0}days." + _SCHEDULE),
    (r"^(s?SATA) Port (\d+) eSATA$",
     "Marks {0} port {1} as an external port: the disk can be hot-plugged and is shown as "
     "removable."),
    (r"^(s?SATA) Port (\d+)$", "Turns {0} port {1} on or off."),
    (r"^Slot (\d+) - (.+)$",
     "Turns expansion slot {0} ({1}) on or off. A card in a disabled slot is not seen at all."),
    (r"^Slot (\d+) Bifurcation$",
     "Splits the lanes of slot {0} into several narrower links, for carrier cards that hold "
     "more than one device (several M.2 drives, say) and have no switch chip of their own. "
     "Auto treats the slot as one link."),
    (r"^Slot (\d+) Error Handling$",
     "Whether PCI Express errors from slot {0} are reported to the firmware, which may then "
     "stop with a PCIe error. Disabling it can get a card going that raises harmless errors."
     + UNDOCUMENTED),
    (r"^Slot (\d+) Limit PCIe Speed$",
     "Caps the link speed of slot {0}. Useful when a riser, cable or marginal card is "
     "unstable at full speed. Auto uses the fastest speed both ends support."),
    (r"^Slot (\d+) Option ROM Download$",
     "Whether the firmware loads the start-up ROM of the card in slot {0}. Needed to boot "
     "from the card or use its own set-up screen. The operating system can use the card "
     "either way, and leaving it off avoids ROMs that slow or hang the start."),
    (r"^Rear USB Port (\d+)$", "Turns rear USB port {0} on or off."),
    (r"^Internal USB Port (\d+)$", "Turns USB header {0} inside the case on or off."),
    (r"^Processor (\d+) (CPU\d+-DIMM\d+)$", "The memory module in socket {1}."),
    (r"^Processor (\d+) Cache Size", "Cache sizes of processor {0}."),
    (r"^Processor (\d+) MicroCode Revision$",
     "Microcode loaded into processor {0} by the firmware. The operating system may load a "
     "newer one."),
    (r"^Processor (\d+) Speed$", "Rated frequency of processor {0}."),
    (r"^Processor (\d+) Stepping$", "Hardware revision of processor {0}."),
    (r"^Processor (\d+) Type$", "Model of processor {0}."),
]
PATTERNS = [(re.compile(rx), text) for rx, text in PATTERNS]


def explain(name):
    """The explanation for a setting, or None when there is none."""
    text = HELP.get(name)
    if text:
        return text
    for rx, template in PATTERNS:
        m = rx.search(name)
        if m:
            return template.format(*m.groups())
    return None
