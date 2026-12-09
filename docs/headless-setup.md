# Getting a headless HP Z640 going

How to run a Z640 with no graphics card and no monitor, written from doing it: a Z640 (board 212A, Xeon E5-2620 v4) with two Tesla V100 cards in the x16 slots and nothing in the machine that can drive a screen.

## Why it needs setting up at all

The Z640 has no onboard graphics and no BMC. By default the BIOS expects to find a video card at start-up. Compute cards such as the Tesla V100 do not count: they show up as a "3D controller" (PCI class `0x0302`), not a VGA adapter (`0x0300`), and carry no video BIOS the firmware can use.

The BIOS has a setting for this, **Headless Boot**. With it enabled the machine starts without a video card. It is off from the factory.

```sh
lspci -nn | grep -E "\[03[0-9a-f]{2}\]"        # what display-class devices are fitted
cat "/sys/class/firmware-attributes/hp-bioscfg/attributes/Headless Boot/current_value"
```

## The order of work

You need a video card in the machine once, to get an operating system installed and Headless Boot switched on. After that it can come out for good.

1. Fit any video card and a monitor. Install Linux, get SSH working, and make sure the machine is reachable on the network without anyone logging in at the console.
2. Enable Headless Boot, by either method below.
3. Set the other settings worth having on a machine nobody sits at (next section).
4. Reboot once with the video card still fitted and confirm the settings held.
5. Shut down, remove the video card, fit the compute cards, power on, and wait for SSH.

If you are already past step 1 and the machine is running Linux, everything else can be done over SSH.

## Method 1: from Linux, through the kernel (recommended)

Linux 6.6 and newer include the `hp-bioscfg` driver. Check that it loaded:

```sh
ls /sys/class/firmware-attributes/hp-bioscfg/attributes | head
sudo modprobe hp-bioscfg        # if the directory is missing
```

Then either use this tool:

```sh
sudo python3 -m z640bios set "Headless Boot=Enable"
```

or write the file yourself:

```sh
cd /sys/class/firmware-attributes/hp-bioscfg
echo Enable | sudo tee "attributes/Headless Boot/current_value"
```

If the bare write fails with `Invalid argument` and the kernel log (`sudo dmesg | tail`) shows `hp_bioscfg: Returned error 0x4`, the firmware wants a credential in the request even though no Setup Password exists. Give the driver one and write again:

```sh
printf %s "anything" | sudo tee "authentication/Setup Password/current_password" >/dev/null
echo Enable | sudo tee "attributes/Headless Boot/current_value"
```

That is what it took on our Z640 (BIOS M60 v02.62) to turn on VT-x. The tool does this step by itself. If a Setup Password really is set (`authentication/Setup Password/is_enabled` reads `1`), write the real one there instead. Do not guess: HP firmware locks password entry after a few wrong tries.

The change takes effect at the next boot.

## Method 2: HP's Replicated Setup tool, by editing the export

This is how the machine in question was first made headless, before we knew the kernel could do it. It is also the route on kernels older than 6.6. It uses HP's own `hp-repsetup` and needs an out-of-tree kernel module.

1. Download **HP Linux Tools** for the workstation from HP's support site (the softpaq we used unpacks to `hp-flash-3.26_x86_64` and `hpuefi-mod-3.07`).
2. Build and load the `hpuefi` module. You need the kernel headers and a compiler. It built for us on a 7.0 kernel.

   ```sh
   cd hpuefi-mod-3.07
   make
   sudo insmod hpuefi.ko
   sudo ./mkdevhpuefi          # creates /dev/hpuefi
   ```

   The module has to be rebuilt after every kernel update. With Secure Boot on, an unsigned module will not load.

3. Export the settings. `hp-repsetup` in the unpacked directory is a wrapper that picks the binary for your distribution.

   ```sh
   cd ../hp-flash-3.26_x86_64
   sudo ./hp-repsetup -g HPSETUP.TXT
   ```

   The file is UTF-16 text. Each setting is a name in the first column followed by indented values, and for a choice the selected option is marked with `*`:

   ```
   Headless Boot
   	*Disable
   	Enable
   ```

4. Edit the file. This is the manual part. Two things matter:

   - **Move the asterisk** to the option you want. Keep the tab at the start of each value line.

     ```
     Headless Boot
     	Disable
     	*Enable
     ```

   - **Delete everything you are not changing.** HP's README says you may, and you should: the full export includes the serial number, UUID, feature byte and other factory fields, and importing it whole asks the firmware to write all of them back. A file holding only the blocks you want is safer and easier to read. [examples/headless.HPSETUP.txt](../examples/headless.HPSETUP.txt) is a ready-made one.

   The file must stay UTF-16 for the import. Most editors keep the encoding. If yours does not, convert around the edit:

   ```sh
   iconv -f UTF-16 -t UTF-8 HPSETUP.TXT > edit.txt
   $EDITOR edit.txt
   iconv -f UTF-8 -t UTF-16 edit.txt > HPSETUP.TXT
   ```

   `hp-repsetup -g -a` writes plain ASCII instead, which is convenient for reading, but HP's README warns that ASCII files cannot be imported by its other tools. We kept an ASCII export as the readable reference and treat UTF-16 as the format for import.

5. Import and reboot.

   ```sh
   sudo ./hp-repsetup -s HPSETUP.TXT
   echo $?            # 0 is success; 135 means one or more settings were refused
   sudo reboot
   ```

   If a Setup Password is set, add `-p password`.

This tool reads and writes the same file format without the module: **Import and export** in the page, or `python3 -m z640bios import HPSETUP.TXT`. It compares the file with the machine and shows the differences before anything is written, and its export can leave the identity fields out.

## Settings worth having on a headless Z640

The first four rows are the built-in **Headless essentials** preset: `sudo python3 -m z640bios preset apply headless`, or the Presets page. Names are as the firmware spells them. Check the allowed values with `python3 -m z640bios get "NAME" -v`.

| Setting | Value | Why |
|---|---|---|
| Headless Boot | Enable | The machine starts with no video card. |
| Power state after power loss | Power On | It comes back by itself after an outage. Nobody is there to press the button. |
| S5 Wake On LAN | Boot to Hard Drive | A magic packet can start it from soft-off, and it boots the system disk rather than the network. |
| POST Delay (in seconds) | Disable | The delay is for people watching a screen. |
| Virtualization Technology (VT-x) | Enable, if you need KVM | Off from the factory. Without it there is no `/dev/kvm`. |
| Intel VT for Directed I/O (VT-d) | Enable only if you pass devices to VMs | With the IOMMU on, the kernel routes card-to-card traffic through it. |
| UEFI Boot Order | your system disk first | A machine waiting on a network boot looks dead from the outside. |
| Configure Legacy Support and Secure Boot | leave as installed | Secure Boot on stops unsigned modules (NVIDIA built by DKMS without an enrolled key, `hpuefi`). |

Leave these alone unless you have a screen attached: SATA controller mode, slot enable and bifurcation settings for slots in use, "Apply Factory Defaults", anything under TPM. The tool asks for a second confirmation on all of them.

## Around the BIOS

- **Remote access is your console.** Have two ways in if you can: SSH on the LAN and a VPN such as Tailscale or WireGuard. Make both start at boot without a login.
- **There is no remote KVM to fall back on.** The Z640 supports Intel AMT, but AMT's remote screen needs Intel integrated graphics, which the Xeon E5 does not have. Plan as if AMT were not there.
- **Disk encryption** that asks for a passphrase at boot will wait forever. Use network unlock, a TPM, or no encryption on the boot volume.
- **A desktop session without a monitor** needs a virtual display (for example GNOME's headless remote login over RDP). The BIOS setting only gets you past the firmware.
- **Kernel updates** do not affect the `hp-bioscfg` route. They do break the `hpuefi` module from Method 2 until it is rebuilt.

## When it does not come back

A headless machine that fails to boot gives you nothing to read. Work from the outside in:

1. Wait. A firmware change can add a training reboot; give it five minutes.
2. Check the link lights and whether it answers ping. If it pings but SSH does not answer, the BIOS is fine and the problem is in the operating system.
3. Listen. The Z640 reports start-up failures with beeps and a blinking power light; HP's maintenance guide for the Z640 lists the codes.
4. Fit a video card and look. This is the real recovery path. Keep a small, bus-powered card that fits a spare slot.
5. If the BIOS itself is the problem, the maintenance guide describes clearing CMOS. Expect that to return Headless Boot to its factory state (off), so the video card has to stay in until you have enabled it again. We have not had to do this, so treat that expectation as a caution, not a tested fact.

Before any risky change, note what you changed. This tool keeps a snapshot of every setting before each batch under `/var/lib/z640-web-bios/snapshots`, and **History and snapshots** in the page can stage the way back.
