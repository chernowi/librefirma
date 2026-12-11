# LibreFirma

A small app for Linux, macOS and Windows for filling in and digitally signing PDF
documents.

![LibreFirma filling in and signing a form](data/screenshot.png)

Open a PDF, fill in its fields, click where the signature should go and save
a signed copy. The visible mark reads, by default:

> Digitally signed by José María Peña García
> on 01/12/2026

The name comes from your certificate. LibreFirma uses the given name and
surname fields when the certificate has them (FNMT, DNIe and most national
CAs do), and falls back to the common name with any trailing ID number
removed. You can change the wording; `{name}` and `{date}` are filled in when
you sign.

The signature is a standard PAdES signature made with
[pyHanko](https://github.com/MatthiasValvekens/pyHanko). Adobe Reader,
Autofirma/VALIDe, `pdfsig` and other validators can check it. Every change
is saved as a new revision of the file, so earlier signatures stay valid.

## Features

- **Certificates you add once.** LibreFirma keeps its own copy of each
  `.p12`/`.pfx` you add, and the password in your system keyring (GNOME
  Keyring or KWallet). You are not asked again. Several certificates can be
  added; pick one with a click.
- **Windows certificates and the DNIe.** On Windows, certificates installed in
  the system (FNMT's, for one) and smart cards such as the DNIe are listed on
  their own. Insert the card and Windows asks for its PIN when you sign; the
  key never leaves the card. Passwords of `.p12` files go to Credential
  Manager.
- **A picture in the mark.** Add a scan of your handwritten signature, a
  logo or a seal; it appears left of the text, or alone if the text is empty.
  LibreFirma keeps its own copy, turned upright and shrunk.
- **Forms.** Text fields, check boxes, radio buttons and drop-downs are
  editable directly on the page. A document's own signature fields show as
  "Click to sign here".
- **Add Text** anywhere on the page, for documents without form fields.
- **Signed and certified documents, apostilles.** The panel lists existing
  signatures and whether the signed content is unchanged, the certification
  level, and attachments. An e-apostille usually carries the apostilled
  document as an attachment: open it from the panel to read or sign it.
- **Protected PDFs.** Files with an owner password (restricted editing) can
  be signed; files that need a password to open ask for it.
- Zoom (Ctrl + scroll), keyboard shortcuts (Ctrl+?, or ⌘ on a Mac), light and dark themes.

## Install

### macOS 15 or later (Apple Silicon)

In Terminal:

```sh
curl -fsSL https://chernowi.github.io/librefirma/install.sh | sh
```

It puts LibreFirma.app in /Applications (or ~/Applications); run it again to
update. Or download the
[disk image](https://github.com/chernowi/librefirma/releases/latest/download/LibreFirma-macos-arm64.dmg)
and drag the app to Applications. Intel Macs aren't supported: Homebrew, where
the bundled GTK comes from, no longer builds it for them. The app is not notarized by Apple, so the
first time open it with right-click › Open. Certificate passwords are kept in
the login keychain. To build it yourself: `packaging/macos/build.sh` (needs
Homebrew).

### Windows 10 and 11

Download [LibreFirma-setup.exe](https://github.com/chernowi/librefirma/releases/latest/download/LibreFirma-setup.exe)
and run it. It installs for your user only, with no administrator rights
(an administrator can choose to install it for everyone), and adds
"Open with LibreFirma" for PDFs without changing your default PDF app. Or,
in PowerShell:

```powershell
irm https://chernowi.github.io/librefirma/install.ps1 | iex
```

It brings its own GTK and Python, so nothing else needs to be installed.
Uninstall it from Settings › Apps. Your settings stay in
`%APPDATA%\LibreFirma` and `%LOCALAPPDATA%\LibreFirma`.

**DNIe and other smart cards** work with any PC/SC card reader. The first
time a DNIe is inserted, Windows Update installs its driver by itself (keep
the card in and stay online for a minute); after that its signing
certificate ("FIRMA") shows up in LibreFirma. The authentication
certificate is hidden, since documents are signed with FIRMA.

### Linux

```bash
curl -fsSL https://chernowi.github.io/librefirma/install.sh | sh
```

On Ubuntu 24.04+, Debian 13+ and their derivatives this adds the signed APT
repository and installs the package (it asks for your password via `sudo`), so
updates arrive with the rest of your system updates.

Everywhere else (Ubuntu 22.04 and 23.x, Debian 12, Fedora, Arch, ...) it
installs the Flatpak, which brings its own GTK and libadwaita, and installs
Flatpak itself first if needed. Updates then come through `flatpak update` and
your software center. On an Ubuntu release past its end of life it first
offers to point APT at `old-releases.ubuntu.com`, where those releases'
packages now live.

Options go after `sh -s --`:

```bash
curl -fsSL https://chernowi.github.io/librefirma/install.sh | sh -s -- --flatpak    # Flatpak even where the .deb works
curl -fsSL https://chernowi.github.io/librefirma/install.sh | sh -s -- --user       # per-user from source, system GTK, no root
curl -fsSL https://chernowi.github.io/librefirma/install.sh | sh -s -- --uninstall
```

### By hand

Ubuntu 24.04+ and Debian 13+: add the repository once,

```bash
sudo install -d -m 0755 /etc/apt/keyrings
curl -fsSL https://chernowi.github.io/librefirma/librefirma.gpg | sudo tee /etc/apt/keyrings/librefirma.gpg >/dev/null
printf 'Types: deb\nURIs: https://chernowi.github.io/librefirma\nSuites: stable\nComponents: main\nSigned-By: /etc/apt/keyrings/librefirma.gpg\n' | sudo tee /etc/apt/sources.list.d/librefirma.sources
```

then:

```bash
sudo apt update && sudo apt install librefirma
```

Other distributions, from a checkout of this repository: `./install.sh`
(`./install.sh --uninstall` removes it).

## Use

1. **Open** a PDF (button, Ctrl+O, drag and drop, or `librefirma file.pdf`).
2. **Fill in** any fields, or use **Add Text** (Ctrl+T) to type anywhere.
3. **Add Certificate…** in the side panel the first time. Tick
   "Remember password" to keep it in the keyring.
4. **Click** on the page to place the signature, or click one of the
   document's signature fields. Drag the box to move it and the round handle
   to resize it.
5. **Sign Document…** saves a signed copy (`name-signed.pdf` by default).
   **Save a Copy** (Ctrl+S) saves your edits without signing.

### Certified documents

A certified PDF (apostilles usually are) says which later changes keep the
certification valid. When only "filling in and signing" is allowed, adding a
*new* signature box makes PDF readers report the certification as broken.
LibreFirma warns before doing that. Signing into an existing signature field
and filling in form fields are fine.

### Getting a .p12 file

If your certificate is installed in Firefox: Settings › Privacy & Security ›
View Certificates › Your Certificates › select it › Backup…. This saves a
`.p12` file protected with a password you choose.

## Limitations

- On Linux, smart cards and the DNIe (PKCS#11) are not supported yet. On
  Windows they are.
- No trusted timestamp (PAdES B-T) or long-term validation data yet.
- The signature panel checks that signed content is unchanged. It does not
  check whether the signer's certificate is trusted.
- XFA forms (the ones that only open properly in Adobe Reader) can be signed
  but not filled in.

## Development

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m librefirma
```

Use the system Python (`/usr/bin/python3`); a conda or pyenv Python usually
lacks the GTK bindings.

```
librefirma/app.py        window, side panel, dialogs
librefirma/pageview.py   page canvas, form widgets, text boxes, signature box
librefirma/document.py   reading signatures/attachments/fields, writing edits
librefirma/signing.py    pyHanko signing and stamp layout
librefirma/certs.py      PKCS#12 loading and name extraction
librefirma/certstore.py  saved certificates, keyring passwords
librefirma/keyring.py    libsecret (Linux) / Credential Manager (Windows)
librefirma/wincert.py    Windows certificate store and smart cards (CNG)
packaging/               .deb build, APT repository, website
packaging/windows/       Windows bundle, launcher and installer
```

### Windows

Install [MSYS2](https://www.msys2.org), and in its **UCRT64** shell:

```bash
packaging/windows/build.sh
```

This installs the MSYS2 packages it needs (GTK 4, libadwaita, Python,
PyGObject, ...), assembles a self-contained app folder in
`build/windows/LibreFirma` with only the DLLs it uses, runs the signing
smoke test against it without MSYS2 on `PATH`, and, if
[Inno Setup 6](https://jrsoftware.org/isinfo.php) is installed, makes
`dist/LibreFirma-<version>-setup.exe`. Run the app from a checkout with
`python -m librefirma` in the UCRT64 shell (after the build, its venv is
`build/windows/venv`).

### Releasing

1. Bump `VERSION` in `librefirma/__init__.py`, the `<releases>` entry in the
   metainfo file and `packaging/debian/changelog`.
2. Tag and push: `git tag v0.2.1 && git push origin v0.2.1`.

The Release workflow builds amd64 and arm64 `.deb`s, installs them in clean
Ubuntu 24.04, Ubuntu 26.04 and Debian 13 containers and signs a test PDF,
builds and installs the Windows installer on a Windows runner, then publishes a GitHub release and the signed APT repository on GitHub
Pages. It needs one secret, `APT_SIGNING_KEY`: an ASCII-armoured GPG private
key without a passphrase, used only for signing the repository.

The web page and `install.sh` live in `packaging/site/`. Pushing a change
there to `main` runs the Site workflow, which republishes GitHub Pages with
the latest release's packages, so the page can change without a new release.

The suggestions form on the page opens a prefilled GitHub issue. To receive
suggestions by email instead, put a [Web3Forms](https://web3forms.com) access
key in its `data-access-key` attribute; the GitHub issue stays available as a
link.

To build a package locally: `packaging/build-deb.sh amd64`.

## License

MIT. The `.deb` bundles pyHanko (MIT), cryptography (Apache-2.0/BSD),
pypdfium2 and PDFium (Apache-2.0/BSD) and uharfbuzz (Apache-2.0/MIT). The
Windows installer also bundles Python (PSF), GTK 4, libadwaita, GLib and
Pango (LGPL-2.1+, as unmodified DLLs from MSYS2) and their dependencies.
