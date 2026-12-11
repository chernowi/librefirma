"""Build the self-contained Windows app folder, ready for the installer.

Run from the top of the repository with MSYS2's UCRT64 Python, in a venv
made with --system-site-packages that has requirements-windows.txt
installed (packaging/windows/build.sh does all of that):

    python packaging/windows/build.py [dest]        (default: build/windows/LibreFirma)

The result is a folder that runs anywhere on Windows 10 or 11 (x64), with
no MSYS2 and nothing else installed:

    bin\\   LibreFirma.exe, Python, GTK 4, libadwaita and their DLLs
    lib\\   Python's standard library and packages, typelibs, image loaders
    share\\ icons, GSettings schemas

Only what LibreFirma uses is copied: the DLLs are found by walking the
import tables of every executable, extension module and loader we ship.
"""

from __future__ import annotations

import compileall
import os
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
PREFIX = Path(sys.base_prefix)  # C:/msys64/ucrt64
PYVER = f"python{sys.version_info[0]}.{sys.version_info[1]}"

# Typelibs LibreFirma's GTK code needs (with their dependencies).
TYPELIBS = [
    "Adw-1", "Gtk-4.0", "Gdk-4.0", "GdkWin32-4.0", "Gsk-4.0", "Graphene-1.0", "Gio-2.0",
    "GioWin32-2.0", "GLib-2.0", "GLibWin32-2.0", "GObject-2.0", "GModule-2.0", "Pango-1.0",
    "PangoCairo-1.0", "HarfBuzz-0.0", "cairo-1.0", "freetype2-2.0", "GdkPixbuf-2.0",
    "win32-1.0",
]
# DLLs the typelibs point at, which nothing imports directly.
TYPELIB_DLLS = [
    "libadwaita-1-0.dll", "libgtk-4-1.dll", "libgraphene-1.0-0.dll", "libpangocairo-1.0-0.dll",
    "libpangowin32-1.0-0.dll", "libharfbuzz-0.dll", "libharfbuzz-gobject-0.dll",
    "libcairo-gobject-2.dll", "libgdk_pixbuf-2.0-0.dll", "libgirepository-2.0-0.dll",
    "libfreetype-6.dll",
]
# PNG for icons, plus the formats a signature picture may come in. No SVG:
# GTK draws the symbolic icons itself, so librsvg (12 MB) stays out.
PIXBUF_LOADERS = ["libpixbufloader-png.dll"]
PIXBUF_LOADERS_OPTIONAL = ["libpixbufloader-jpeg.dll", "libpixbufloader-gif.dll",
                           "libpixbufloader-bmp.dll", "libpixbufloader-tiff.dll"]
HELPERS = ["gspawn-win64-helper.exe", "gspawn-win64-helper-console.exe"]

# Standard library parts LibreFirma never imports.
STDLIB_SKIP = {
    "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "pydoc_data", "venv",
    "site-packages", "config-3.14", "__phello__", "_pyrepl", "turtle.py", "doctest.py",
    "pydoc.py", "sqlite3", "curses", "dbm", "xmlrpc", "wsgiref", "zipapp.py",
}
DYNLOAD_SKIP = re.compile(r"^_(tkinter|test|xxtestfuzz|ctypes_test|testcapi|testinternalcapi|"
                          r"testbuffer|testimportmultiple|testmultiphase|testsinglephase|"
                          r"testclinic|testlimitedcapi|testexternalinspection|sqlite3|curses|dbm|gdbm)|^xx")
# Installed packages we don't ship (build tools and their bits).
PACKAGE_SKIP = re.compile(
    r"^(pip|setuptools|_distutils_hack|distutils-precedence\.pth|pycparser|distlib|"
    r"README\.txt|libxml2\.py|drv_libxml2\.py|libxml2mod.*|__pycache__|packaging|"
    r"yaml|_yaml|pyyaml|oscrypto|"  # pyHanko's CLI config / old crypto backend
    r"[^/]*\.dll\.a)($|[-.])", re.I)


# Build leftovers in packages: C sources, Cython, type stubs, import libraries.
JUNK = (".pyc", ".pyo", ".dll.a", ".a", ".pdb", ".c", ".h", ".pyx", ".pxd", ".pxi", ".pyi")
# fontTools parts that subsetting a TrueType font never touches.
FONTTOOLS_SKIP = {"ufoLib", "mtiLib", "voltLib", "svgLib", "merge", "qu2cu", "cu2qu", "mtiLib",
                  "afmLib", "fontBuilder.py", "help.py", "ttx.py", "annotations"}


def objdump_imports(path: Path) -> list[str]:
    out = subprocess.run([str(PREFIX / "bin" / "objdump.exe"), "-p", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return re.findall(r"DLL Name: (\S+)", out)


def copy_tree(src: Path, dst: Path, skip=lambda rel: False):
    for root, dirs, files in os.walk(src):
        rel_root = Path(os.path.relpath(root, src))  # MSYS2 mixes / and \
        dirs[:] = [d for d in dirs if d != "__pycache__" and not skip((rel_root / d).as_posix())]
        for f in files:
            rel = (rel_root / f).as_posix()
            if f.endswith(JUNK) or skip(rel):
                continue
            (dst / rel_root).mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(root) / f, dst / rel_root / f)


def make_ico(svg: Path, ico: Path):
    """Multi-size .ico (PNG entries) from the app's SVG icon."""
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    images = []
    for s in sizes:
        png = subprocess.run([str(PREFIX / "bin" / "rsvg-convert.exe"), "-w", str(s), "-h", str(s),
                              str(svg)], capture_output=True, check=True).stdout
        images.append(png)
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, data = b"", b""
    for s, png in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    ico.write_bytes(header + entries + data)


def build_launcher(dest: Path, work: Path):
    from librefirma import VERSION

    work.mkdir(parents=True, exist_ok=True)
    make_ico(REPO / "data" / "io.github.chernowi.LibreFirma.svg", work / "librefirma.ico")
    nums = (VERSION.split(".") + ["0", "0", "0"])[:3]
    rc = (HERE / "launcher.rc").read_text(encoding="utf-8")
    rc = rc.replace("@VERSION@", VERSION).replace("@VERSION_COMMAS@", ",".join(nums + ["0"]))
    (work / "launcher.rc").write_text(rc, encoding="utf-8")
    shutil.copy2(HERE / "librefirma.manifest", work / "librefirma.manifest")
    subprocess.run([str(PREFIX / "bin" / "windres.exe"), "launcher.rc", "-O", "coff", "-o",
                    "launcher.res"], cwd=work, check=True)
    inc = sysconfig.get_paths()["include"]
    libdir = PREFIX / "lib"
    pylib = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    gcc = str(PREFIX / "bin" / "gcc.exe")
    # bin\LibreFirma.exe embeds Python, so Windows shows our name and icon.
    subprocess.run([gcc, "-O2", "-municode", "-mwindows", str(HERE / "launcher.c"),
                    str(work / "launcher.res"), f"-I{inc}", f"-L{libdir}", f"-l{pylib}",
                    "-lshell32", "-o", str(dest / "bin" / "LibreFirma.exe")], check=True)
    shutil.copy2(work / "librefirma.ico", dest / "share" / "librefirma.ico")


def main():
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / "build" / "windows" / "LibreFirma"
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "bin").mkdir(parents=True)
    (dest / "share").mkdir()

    # Python: standard library and packages.
    stdlib = PREFIX / "lib" / PYVER
    lib = dest / "lib" / PYVER
    copy_tree(stdlib, lib, lambda rel: rel.split("/")[0] in STDLIB_SKIP
              or (rel.startswith("lib-dynload/") and DYNLOAD_SKIP.match(rel.split("/")[1])))
    site = lib / "site-packages"
    site.mkdir()
    sources = [Path(p) for p in dict.fromkeys(
        [sysconfig.get_paths()["purelib"], sysconfig.get_paths()["platlib"],
         str(stdlib / "site-packages")])]
    for src in sources:
        if not src.is_dir():
            continue
        for item in src.iterdir():
            if PACKAGE_SKIP.match(item.name) or (site / item.name).exists():
                continue
            if item.name == "fontTools":
                copy_tree(item, site / item.name, lambda rel: rel.split("/")[0] in FONTTOOLS_SKIP)
            elif item.is_dir():
                copy_tree(item, site / item.name)
            else:
                shutil.copy2(item, site / item.name)
    copy_tree(REPO / "librefirma", site / "librefirma")

    # Executables.
    for exe in ["python.exe", "pythonw.exe", *HELPERS]:
        shutil.copy2(PREFIX / "bin" / exe, dest / "bin" / exe)
    build_launcher(dest, REPO / "build" / "windows" / "launcher")

    # GObject introspection data.
    gir = dest / "lib" / "girepository-1.0"
    gir.mkdir(parents=True)
    for name in TYPELIBS:
        shutil.copy2(PREFIX / "lib" / "girepository-1.0" / f"{name}.typelib", gir)

    # Image loaders.
    loaders_rel = Path("lib/gdk-pixbuf-2.0/2.10.0")
    (dest / loaders_rel / "loaders").mkdir(parents=True)
    src_loaders = PREFIX / loaders_rel / "loaders"
    loaders = PIXBUF_LOADERS + [n for n in PIXBUF_LOADERS_OPTIONAL if (src_loaders / n).exists()]
    for name in loaders:
        shutil.copy2(src_loaders / name, dest / loaders_rel / "loaders")
    print("pixbuf loaders:", ", ".join(loaders))
    cache = (PREFIX / loaders_rel / "loaders.cache").read_text(encoding="utf-8")
    blocks = [b for b in cache.split("\n\n") if any(n in b for n in loaders)]
    (dest / loaders_rel / "loaders.cache").write_text("\n\n".join(blocks) + "\n", encoding="utf-8")

    # DLLs: everything reachable from what we ship, found in the MSYS2 prefix
    # (Windows' own DLLs are not there and stay out).
    available = {p.name.lower(): p for p in (PREFIX / "bin").glob("*.dll")}
    queue = [p for p in dest.rglob("*") if p.suffix.lower() in (".exe", ".pyd", ".dll")]
    queue += [available[n.lower()] for n in TYPELIB_DLLS]
    seen: set[str] = set()
    while queue:
        path = queue.pop()
        for name in objdump_imports(path):
            key = name.lower()
            if key in seen or key not in available:
                continue
            seen.add(key)
            shutil.copy2(available[key], dest / "bin" / available[key].name)
            queue.append(available[key])
    for name in TYPELIB_DLLS:
        if not (dest / "bin" / name).exists():
            shutil.copy2(available[name.lower()], dest / "bin" / name)

    # Icons: the symbolic Adwaita icons GTK draws, and LibreFirma's own.
    icons = dest / "share" / "icons"
    adw = PREFIX / "share" / "icons" / "Adwaita"
    (icons / "Adwaita").mkdir(parents=True)
    shutil.copy2(adw / "index.theme", icons / "Adwaita")
    copy_tree(adw / "symbolic", icons / "Adwaita" / "symbolic")
    hicolor = icons / "hicolor"
    (hicolor / "scalable" / "apps").mkdir(parents=True)
    shutil.copy2(PREFIX / "share" / "icons" / "hicolor" / "index.theme", hicolor)
    shutil.copy2(REPO / "data" / "io.github.chernowi.LibreFirma.svg", hicolor / "scalable" / "apps")
    for theme in (icons / "Adwaita", hicolor):
        subprocess.run([str(PREFIX / "bin" / "gtk4-update-icon-cache.exe"), "-q", "-t", "-f",
                        str(theme)], check=True)

    # GSettings schemas (GTK reads its file chooser and settings schemas).
    schemas = dest / "share" / "glib-2.0" / "schemas"
    schemas.mkdir(parents=True)
    for xml in (PREFIX / "share" / "glib-2.0" / "schemas").glob("org.gtk.gtk4.*.gschema.xml"):
        shutil.copy2(xml, schemas)
    subprocess.run([str(PREFIX / "bin" / "glib-compile-schemas.exe"), str(schemas)], check=True)
    for xml in schemas.glob("*.xml"):
        xml.unlink()

    # Licenses of what we bundle.
    shutil.copy2(REPO / "LICENSE", dest / "LICENSE.txt")

    # OpenSSL's legacy provider: many .p12 files (FNMT's among them) use
    # RC2/3DES. The launcher points OPENSSL_MODULES here.
    (dest / "lib" / "ossl-modules").mkdir()
    shutil.copy2(PREFIX / "lib" / "ossl-modules" / "legacy.dll", dest / "lib" / "ossl-modules")
    queue = [dest / "lib" / "ossl-modules" / "legacy.dll"]
    while queue:
        for name in objdump_imports(queue.pop()):
            if name.lower() in available and not (dest / "bin" / name).exists():
                shutil.copy2(available[name.lower()], dest / "bin" / name)
                queue.append(available[name.lower()])

    # Byte-compile next to the sources and drop the sources (half the size),
    # except LibreFirma's own, which stay readable.
    compileall.compile_dir(str(lib), quiet=1, workers=0, legacy=True)
    for py in lib.rglob("*.py"):
        if "site-packages/librefirma" not in py.as_posix() and py.with_suffix(".pyc").exists():
            py.unlink()

    total = sum(p.stat().st_size for p in dest.rglob("*") if p.is_file())
    print(f"{dest}: {total / 1e6:.1f} MB, {len(seen)} DLLs")


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    main()
