"""Render LibreFirma's window to a PNG, for checking the Windows build
without driving the desktop.

    python packaging/windows/screenshot.py out.png [document.pdf] [--dark]
"""
import sys

from gi.repository import GLib

from librefirma import app as lf

out = sys.argv[1]
pdf = next((a for a in sys.argv[2:] if not a.startswith("--")), None)


def capture(win):
    from gi.repository import Graphene, Gtk

    paintable = Gtk.WidgetPaintable.new(win)
    w, h = win.get_width(), win.get_height()
    snap = Gtk.Snapshot()
    paintable.snapshot(snap, w, h)
    node = snap.to_node()
    tex = win.get_native().get_renderer().render_texture(node, Graphene.Rect().init(0, 0, w, h))
    tex.save_to_png(out)
    print("saved", out, w, h)
    win.get_application().quit()
    return False


application = lf.Application()


def activated(a):
    from gi.repository import Adw

    if "--dark" in sys.argv:
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    win = a.get_active_window()
    if pdf:
        win._open_now(pdf)
    GLib.timeout_add(3500, capture, win)


application.connect_after("activate", activated)
sys.exit(application.run([sys.argv[0]]))
