# Example import files

`headless.HPSETUP.txt` holds only the settings a Z640 needs to run with no video card. It is in the HPSETUP layout, saved as plain UTF-8 so it reads well here.

- With this tool: `sudo python3 -m z640bios import examples/headless.HPSETUP.txt` shows what would change; add `--apply` to write it. The page's **Import and export** section takes the same file.
- With HP's `hp-repsetup`: convert it to UTF-16 first, `iconv -f UTF-8 -t UTF-16 headless.HPSETUP.txt > HPSETUP.TXT`, then `sudo ./hp-repsetup -s HPSETUP.TXT`.

The file also turns on Wake On LAN and makes the machine power on by itself after an outage. Delete the blocks you do not want. Option names are those of BIOS M60 v02.62; the comparison step flags any your firmware spells differently.
