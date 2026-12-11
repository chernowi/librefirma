# PyInstaller spec for the macOS app bundle. Run by packaging/macos/build.sh:
#   pyinstaller --noconfirm --distpath build/macos/dist --workpath build/macos/work packaging/macos/LibreFirma.spec
# PyInstaller's GObject hooks recompile the typelibs to load the bundled
# dylibs (@loader_path), bundle the GdkPixbuf loaders and GSettings schemas,
# and ad-hoc sign every binary.
import os
import re

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

REPO = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
VERSION = re.search(r'^VERSION = "(.*)"', open(os.path.join(REPO, "librefirma", "__init__.py")).read(),
                    re.M).group(1)
APP_ID = "io.github.chernowi.LibreFirma"

a = Analysis(
    [os.path.join(SPECPATH, "launcher.py")],
    pathex=[REPO],
    datas=[
        (os.path.join(REPO, "packaging", "smoke-test.py"), "."),
        (os.path.join(REPO, "data", f"{APP_ID}.svg"), "share/icons/hicolor/scalable/apps"),
        *collect_data_files("pyhanko"),
        *collect_data_files("pyhanko_certvalidator"),
    ],
    hiddenimports=[
        *collect_submodules("librefirma"),
        *collect_submodules("pyhanko"),
        *collect_submodules("pyhanko_certvalidator"),
        "gi.repository.Adw", "gi.repository.Gtk", "gi.repository.Gdk", "gi.repository.Gsk",
        "gi.repository.GdkPixbuf", "gi.repository.Graphene", "gi.repository.Pango",
        "gi.repository.PangoCairo", "gi.repository.HarfBuzz", "gi.repository.cairo",
        "uharfbuzz", "fontTools.subset", "fontTools.ttLib",
        # only the bundled smoke test imports these
        "platform", "tempfile", "cryptography.hazmat.primitives.asymmetric.rsa",
        "cryptography.hazmat.primitives.serialization.pkcs12", "cryptography.x509.oid",
    ],
    hooksconfig={
        "gi": {
            "icons": ["Adwaita", "hicolor"],
            "themes": [],
            "languages": [],
            "module-versions": {"Gtk": "4.0", "Gdk": "4.0", "Gsk": "4.0"},
        },
    },
    excludes=["tkinter", "PIL", "numpy",
              "gi.repository.Gst", "gi.repository.WebKit2", "gi.repository.Secret"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="LibreFirma",
    console=False,
    argv_emulation=False,
    codesign_identity=None,  # ad-hoc
)
coll = COLLECT(exe, a.binaries, a.datas, name="LibreFirma")
app = BUNDLE(
    coll,
    name="LibreFirma.app",
    icon=os.path.join(REPO, "build", "macos", "LibreFirma.icns"),
    bundle_identifier=APP_ID,
    version=VERSION,
    info_plist={
        "CFBundleName": "LibreFirma",
        "CFBundleDisplayName": "LibreFirma",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "NSHighResolutionCapable": True,
        "LSApplicationCategoryType": "public.app-category.productivity",
        "NSHumanReadableCopyright": "© 2026 LibreFirma contributors, MIT License",
        "NSDesktopFolderUsageDescription": "LibreFirma opens and saves the PDFs you choose.",
        "NSDocumentsFolderUsageDescription": "LibreFirma opens and saves the PDFs you choose.",
        "NSDownloadsFolderUsageDescription": "LibreFirma opens and saves the PDFs you choose.",
    },
)
