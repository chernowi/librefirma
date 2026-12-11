"""Entry point of the macOS app bundle (frozen with PyInstaller).

`LibreFirma.app/Contents/MacOS/LibreFirma --smoke-test` runs the bundled
packaging/smoke-test.py inside the frozen app, which is how the release
workflow checks the bundle; it never runs any other file.
"""
import os
import sys

# GTK's OpenGL renderer on macOS draws an empty black window where OpenGL is
# unavailable or broken (virtual machines, for one). Cairo draws everything
# on the CPU, which is plenty for a page and a side panel. GSK_RENDERER set
# by the user still wins.
os.environ.setdefault("GSK_RENDERER", "cairo")

if getattr(sys, "frozen", False) and sys.argv[1:] == ["--smoke-test"]:
    import runpy

    sys.argv = sys.argv[:1]
    runpy.run_path(os.path.join(sys._MEIPASS, "smoke-test.py"), run_name="__main__")
    sys.exit(0)

from librefirma.app import main  # noqa: E402

sys.exit(main(sys.argv))
