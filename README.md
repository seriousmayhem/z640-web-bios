# z640-web-bios

A web page for changing the BIOS settings of an HP Z640 that has no graphics card, no monitor and no BMC.

![The Boot section with two explanations open and one change staged](docs/screenshot.png)

The Z640 is a cheap way to run two big compute GPUs. Cards like the Tesla V100 have no display outputs, and with both x16 slots full there is no room left for a card that does. The F10 setup screen is then out of reach: every BIOS change means pulling a GPU and fitting a video card.

Linux can already talk to the HP firmware. The `hp-bioscfg` driver (mainline since Linux 6.6) lists every setting under `/sys/class/firmware-attributes/hp-bioscfg`. This tool puts a page in front of that interface, so you can change settings from a browser over SSH or a VPN, see what you are about to write, and get back to where you were.

It needs Python 3.9 or newer and nothing else. No HP software, no kernel module to build.

> [!WARNING]
> This writes firmware settings on a machine you cannot see boot. A wrong value can leave it stuck at a screen nobody is watching, and the fix is opening the case. The tool asks twice before the changes most likely to do that, but it cannot know your hardware. Read [Getting a headless Z640 going](docs/headless-setup.md) before you change anything that touches booting.

## What it does

- Shows every setting the firmware exposes (216 on a Z640 with BIOS M60 v02.62), grouped the way the F10 menu roughly is, with search.
- Explains each setting. The **i** badge beside a name opens a plain-language description, and search looks through the descriptions too.
- Stages changes. Nothing is written until you review the list and confirm.
- Has presets: named groups of settings applied together, some built in and any number of your own.
- Checks each value against what the firmware says it accepts before writing anything. One bad value stops the whole batch.
- Asks for explicit confirmation before changes that can lock you out: turning Headless Boot off, boot order, Secure Boot mode, SATA mode, disabling a slot or the network port, TPM, factory defaults.
- Saves a snapshot of every setting before each batch, keeps a history of what was written, and can stage the way back to any snapshot.
- Reads and writes HP's `HPSETUP.TXT` format, so a file from `hp-repsetup`, BiosConfigUtility or the F10 "Replicated Setup" menu can be compared with the machine and applied. Exports can leave out the serial number, UUID, MAC address and Windows licence marker.
- Reminds you which changes are still waiting for a reboot, and can reboot the machine if you allow it.
- Has a command line for the same things.

## Quick start

On the Z640:

```sh
git clone https://github.com/seriousmayhem/z640-web-bios.git
cd z640-web-bios
sudo python3 -m z640bios serve
```

It prints the address and where the access token is. It listens on `127.0.0.1:8640` only, so from your own computer open a tunnel:

```sh
ssh -L 8640:127.0.0.1:8640 you@the-z640
```

Then open <http://localhost:8640/> and paste the token. `sudo python3 -m z640bios token` prints it again.

Without `sudo` the page still works but is read-only, which is a safe way to look around first.

To try the page without a real BIOS behind it, build a stand-in from the Z640 capture in this repository:

```sh
python3 tests/fake.py /tmp/fake-bios
python3 -m z640bios --sysfs /tmp/fake-bios --state-dir /tmp/fake-state serve
```

### Run it as a service

```sh
sudo git clone https://github.com/seriousmayhem/z640-web-bios.git /opt/z640-web-bios
sudo cp /opt/z640-web-bios/systemd/z640-web-bios.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now z640-web-bios
cd /opt/z640-web-bios && sudo python3 -m z640bios token      # prints the access token
```

Edit `ExecStart` in the unit to change the address or add `--allow-reboot`. To serve it inside another site instead, use `systemd/z640-web-bios-proxy.service` ([Embedding](docs/embedding.md)).

## Explanations

HP publishes no reference for the Z640's settings under the names the firmware uses. The descriptions in `z640bios/helptext.py` were put together from HP's Computer Setup chapters for this and related workstations, Intel's documentation of the underlying features, and running the machine. About a dozen settings have no description anywhere we could find; their text says so and gives only what the name implies. Corrections are welcome.

## Presets

![The Presets page](docs/presets.png)

A preset is a named group of setting values. Choosing one compares it with the machine and stages the differences, so it passes through the same review, warnings and snapshot as any other change. A preset writes nothing by itself.

Built in:

| Preset | What it sets |
|---|---|
| Headless essentials | Headless Boot on, no POST delay, power on after a power cut, Wake On LAN to disk, standby power kept for wake-up, no cover-removal prompt |
| Compute GPUs | 64-bit MMIO for cards with very large memory windows, VT-d off so card-to-card transfers take the direct path |
| Virtual machines | VT-x on |
| Virtual machines with PCI passthrough | VT-x, VT-d and PCIe ACS on |

To make your own, change the settings you want in the page and choose **Save as preset…** in the bar at the bottom, or use the command line. Your presets live in `presets.json` in the state directory and can be downloaded as trimmed `HPSETUP.TXT` files for HP's tools. They are useful after a BIOS reset or update returns settings to their defaults, and for bringing a second machine to the same state. A preset cannot hold read-only or identity fields.

```sh
python3 -m z640bios preset list
python3 -m z640bios preset show headless
sudo python3 -m z640bios preset apply headless
sudo python3 -m z640bios preset save "Night shift" "FAN Idle Mode=++----" "Turbo Mode=Disable"
sudo python3 -m z640bios preset delete night-shift
```

The built-in presets are written for BIOS M60 v02.62. On other firmware, names or values that do not exist are reported and left alone.

## Reaching it remotely

| How | Command | Notes |
|---|---|---|
| SSH tunnel | `ssh -L 8640:127.0.0.1:8640 host` | The default. Nothing is exposed on the network. |
| Tailscale or WireGuard address | `serve --listen 100.x.y.z` | The VPN encrypts. Only VPN peers can connect. |
| Tailscale Serve | `tailscale serve --bg 8640`, plus `serve --allow-host name.tailnet.ts.net` | HTTPS inside the tailnet. |
| LAN with TLS | `serve --listen 0.0.0.0 --tls-cert cert.pem --tls-key key.pem` | Bring your own certificate. |
| Inside another site | `serve --listen unix:/run/z640-web-bios/web.sock --behind-proxy --proxy-user NAME` | The site signs people in and proxies to the socket. See [Embedding](docs/embedding.md). |

When TLS ends in front of the server (Tailscale Serve, a reverse proxy) add `--secure-cookie`, so the browser sends the session cookie over HTTPS only.

Do not put this on the open internet. Listening beyond localhost without TLS sends the token, and any BIOS password you type, in clear text; the server warns when you start it that way.

## Security model

The server runs as root, because writing BIOS settings needs root. It is standard-library Python and has no dependencies to audit.

- **Access token.** Every request needs it, either as `Authorization: Bearer` or through a session cookie started with it (HttpOnly, SameSite=Strict, 12 hours; Secure over TLS or with `--secure-cookie`). The token is 256 random bits in a root-only file; a token file others can read is set back to 0600 at start. Ten wrong tries lock sign-in for five minutes.
- **Or a parent site.** With `--behind-proxy` there is no token: the server listens on a unix socket only the parent's account may open and takes the person's name from `X-Forwarded-User`. See [Embedding](docs/embedding.md).
- **Localhost by default.** You choose to expose it further.
- **Host check.** Requests whose `Host` header is a name other than this machine's are refused, which blocks DNS rebinding from a browser on your network. Add names with `--allow-host`.
- **No cross-site writes.** Changes must be JSON with a custom header and a matching `Origin`. A form on another site cannot produce that.
- **Risky changes are confirmed by name.** The page sends the names whose warnings it showed; the server works the warnings out again and writes nothing unless each one is in the list.
- **No request smuggling.** An answer given before a request's body was read closes the connection, `Transfer-Encoding` is refused and `POST` needs `Content-Length`, so a body is never taken for a second request.
- **Not framed.** Standalone, no other page may frame it; behind a proxy, only the parent's own origin (`--frame-ancestors` overrides).
- **No inline script.** The page is served with `Content-Security-Policy: default-src 'self'`.
- **BIOS Setup Password.** If you enter one it goes to the kernel driver and nowhere else. It is not stored or logged. The driver keeps it in kernel memory until reboot.
- **Local files.** Snapshots and history live in `/var/lib/z640-web-bios` (mode 0700). Snapshots contain the serial number and similar. History entries hide the values of identity fields; the history keeps its newest 5000 entries. Errors about the server's own files are logged, not shown with their paths.

What it does not protect against: anyone who already has root on the machine, and anyone who has the token (or, behind a proxy, the parent site's account).

## Command line

```sh
python3 -m z640bios list                    # everything, grouped
python3 -m z640bios list boot               # names containing "boot"
python3 -m z640bios get "Headless Boot" -v
sudo python3 -m z640bios set "Headless Boot=Enable" "Power state after power loss=Power On"
python3 -m z640bios export --ascii --redact -            # HPSETUP text to the terminal
sudo python3 -m z640bios import HPSETUP.TXT              # compare only
sudo python3 -m z640bios import HPSETUP.TXT --apply
```

`set` and `import --apply` refuse risky changes unless you add `--yes-risky`, which confirms all of them. Use `get -v` to see what a setting means and the values it accepts; names and values are the firmware's own and are case-sensitive.

## How it works, and what we learned on a real Z640

Each setting is a directory under `/sys/class/firmware-attributes/hp-bioscfg/attributes/` with a `type`, a `current_value` and, by type, the allowed options, bounds or list elements. Reading is open to any user. Writing `current_value` as root makes the driver call the firmware over WMI. Most settings take effect at the next boot.

Things the documentation does not tell you, found on a Z640 (board 212A, BIOS M60 v02.62, Linux 7.0):

- **The 0x4 refusal.** With no Setup Password set, a plain write was refused: `Invalid argument` from the write, and `hp_bioscfg: Returned error 0x4, "Invalid command type"` in the kernel log. After writing any value to `authentication/Setup Password/current_password`, the same write was accepted and the setting (VT-x) was on after the reboot. The driver still reports no Setup Password, and the read-only setting `Admin Password Present` still says `No`, so nothing was set; the firmware seems to want a credential field in the request even when there is nothing to check it against. This tool does that for you: if a write is refused, no Setup Password is set and you supplied none, it sends a placeholder credential and retries once. It never guesses when a password is set, because wrong guesses count towards the BIOS lock-out.
- **`new_password` does not set a password.** In the mainline driver source we read (December 2026), writing `new_password` only stores the text in the driver. This tool does not offer to set or change BIOS passwords.
- **Read-only settings** are the ones whose `current_value` file has no write permission. The tool relies on that.
- **`scalar_increment` cannot be trusted.** The driver reports steps that the current values themselves do not follow (a step of 100 for a value in 1 to 65535 that reads 100). The tool checks the bounds and leaves the step to the firmware.
- **"/" becomes "!" in names**, because a file name cannot hold a slash: `Intel VT for Directed I!O (VT-d)`. The page and HPSETUP files show the slash.
- **`pending_reboot` covers only some settings.** The driver sets it for a few changes, not all. The tool keeps its own list of what was written since boot.
- **Boot order** is written as a semicolon-separated list; the driver converts it for the firmware.

## Other HP machines

Nothing in the code is specific to the Z640 except the notes, the grouping and the list of risky settings, which key on setting names. Any HP business desktop, workstation or notebook that `hp-bioscfg` supports should work, with unfamiliar settings landing in "Other". It has only been run on a Z640. If you try another model, `python3 -m z640bios list --json --redact` produces a capture like the one in `tests/fixtures`, which is useful in a bug report.

## Limits

- Writing settings has been exercised by the test suite against a stand-in tree, and by hand on the Z640 through the same kernel files. The tool's own automatic retry with a placeholder credential has not yet been run against real firmware.
- It cannot set, change or clear BIOS passwords.
- It cannot flash the BIOS. Use `fwupd` or HP's `hp-flash`.
- It needs a machine that boots far enough to run Linux. If a setting stops the boot, see the recovery section of [the headless guide](docs/headless-setup.md).
- Some settings are not exposed by the firmware over this interface at all.

## Development

```sh
python3 -m unittest discover -s tests
```

The tests build a stand-in firmware tree from `tests/fixtures/z640-m60-v02.62.json`, a capture of a real Z640 with identifying values blanked.

## License

MIT. See [LICENSE](LICENSE). Not affiliated with or endorsed by HP.
