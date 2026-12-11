"""Main window and application."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

from . import APP_ID, APP_NAME, VERSION, WEBSITE, certs, document, picture, signing  # noqa: E402
from .certstore import CertStore  # noqa: E402
from .pageview import PageView  # noqa: E402
from .settings import Settings, cache_dir  # noqa: E402

WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
MOD = "⌘" if MACOS else "Ctrl+"  # how shortcuts are written in tooltips

CSS = """
.page-view { color: @accent_color; }
.canvas { background-color: mix(@window_bg_color, @window_fg_color, 0.07); }
.hint-pill { border-radius: 999px; padding: 6px 14px; }
.hint-pill button { margin: -4px -8px -4px 4px; min-height: 24px; padding: 0 10px; }
.page-nav { border-radius: 999px; padding: 2px; }
.page-nav label { font-feature-settings: "tnum"; min-width: 64px; }
.stamp-text { padding: 8px 10px; font-size: 0.95em; }
.stamp-frame { border-radius: 12px; }
.sign-bar { padding: 12px; }

/* form fields drawn over the page: always dark text on a light tint */
.pdf-field, .pdf-check {
  background-color: mix(white, @accent_bg_color, 0.13);
  color: #1c1c1c; caret-color: #1c1c1c;
  border-radius: 1px; padding: 0 2px; margin: 0;
  min-height: 0; min-width: 0; box-shadow: none; border: none;
}
.pdf-field:focus-within, .pdf-check:focus-visible {
  outline: 1.5px solid @accent_bg_color; outline-offset: 0;
  background-color: mix(white, @accent_bg_color, 0.2);
}
.pdf-multiline, .pdf-multiline text { background-color: mix(white, @accent_bg_color, 0.13); color: #1c1c1c; }
.pdf-check { padding: 0; }
.pdf-check:checked { background-color: mix(white, @accent_bg_color, 0.13); color: #1c1c1c; }
.pdf-check label, .pdf-choice label { padding: 0; margin: 0; }
.pdf-choice { padding: 0 3px; }
.pdf-choice > button { padding: 0; min-height: 0; min-width: 0; background: none; box-shadow: none; }

.free-text { border-radius: 2px; padding: 0; }
.free-text-entry { color: #111; caret-color: #111; padding: 0 2px; min-height: 0; background: none; }
.free-text-grip, .free-text-remove { opacity: 0; color: @accent_color; -gtk-icon-size: 12px; min-width: 16px; }
.free-text-remove { padding: 0; min-height: 16px; margin: 0; border-radius: 999px; }
.free-text:hover, .free-text:focus-within { outline: 1px dashed alpha(@accent_color, 0.8); }
/* while editing, lift the text off the page so it stays readable */
.free-text:focus-within { background-color: alpha(white, 0.92); outline-style: solid; }
.free-text:hover .free-text-grip, .free-text:focus-within .free-text-grip,
.free-text:hover .free-text-remove, .free-text:focus-within .free-text-remove { opacity: 1; }
.hint-pill spinbutton { min-height: 28px; }
"""

PLACEHOLDER_NAME = "Your Name"


def _filters(name, mimes, suffixes):
    f = Gtk.FileFilter(name=name)
    for m in mimes:
        f.add_mime_type(m)
    for s in suffixes:
        f.add_suffix(s)
    store = Gio.ListStore.new(Gtk.FileFilter)
    store.append(f)
    return store, f


def _pdf_filters():
    return _filters("PDF documents", ["application/pdf"], ["pdf"])


def _cert_filters():
    return _filters("Certificates (.p12, .pfx)", ["application/x-pkcs12"], ["p12", "pfx"])


def _picture_filters():
    return _filters("Pictures", picture.MIME_TYPES, picture.SUFFIXES)


def _texture(pic: signing.Picture) -> Gdk.Texture:
    fmt = Gdk.MemoryFormat.R8G8B8A8 if pic.channels == 4 else Gdk.MemoryFormat.R8G8B8
    return Gdk.MemoryTexture.new(pic.width, pic.height, fmt, GLib.Bytes.new(pic.data),
                                 pic.width * pic.channels)


def _date(dt: datetime | None) -> str:
    return dt.astimezone().strftime("%d/%m/%Y %H:%M") if dt else "unknown date"


def _size(n: int | None) -> str:
    if n is None:
        return ""
    for unit in ("bytes", "KB", "MB"):
        if n < 1024 or unit == "MB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def _esc(text: str) -> str:
    return GLib.markup_escape_text(text or "")


class Window(Adw.ApplicationWindow):
    def __init__(self, app: "Application"):
        super().__init__(application=app, title=APP_NAME, width_request=360, height_request=480)
        self.settings = app.settings
        self.store = CertStore(self.settings)
        w, h = self.settings.get("window_size", [1180, 800])
        self.set_default_size(w, h)

        self.pdf = None
        self.pdf_path: Path | None = None
        self.pdf_password: str | None = None
        self.picture: signing.Picture | None = None
        try:
            if picture.stored_path().is_file():
                self.picture = picture.load(picture.stored_path())
        except picture.PictureError:
            pass
        self.info: document.DocumentInfo | None = None
        self._analysis_token = 0
        self._closing_ok = False
        self._busy = False
        # Documents the current one was opened from as an attachment:
        # (path, password, page index), innermost last. Back pops one.
        self._parents: list[tuple[Path, str | None, int]] = []

        self._build()
        self._install_actions()
        self._refresh_certificates()
        self._refresh_stamp()
        self._refresh_state()
        self.connect("close-request", self._on_close_request)
        if self.store.system_supported:
            self.connect("notify::is-active", self._on_active_changed)

    # ---- layout ---------------------------------------------------------

    def _build(self):
        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)

        self.split = Adw.OverlaySplitView(
            sidebar_position=Gtk.PackType.END,
            min_sidebar_width=320, max_sidebar_width=400, sidebar_width_fraction=0.32,
        )
        self.toasts.set_child(self.split)
        self.split.set_content(self._build_content())
        self.split.set_sidebar(self._build_sidebar())

        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 760sp"))
        bp.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(bp)

        drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop.connect("drop", lambda _t, f, _x, _y: self.open_file(f.get_path()) or True)
        self.split.add_controller(drop)

    def _build_content(self):
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title=APP_NAME)
        header.set_title_widget(self.title)

        open_btn = Gtk.Button(action_name="win.open", tooltip_text=f"Open a PDF ({MOD}O)")
        open_btn.set_child(Adw.ButtonContent(icon_name="document-open-symbolic", label="Open"))
        self.back_btn = Gtk.Button(icon_name="go-previous-symbolic", action_name="win.back",
                                   visible=False)
        header.pack_start(self.back_btn)
        header.pack_start(open_btn)

        self.text_toggle = Gtk.ToggleButton(tooltip_text=f"Add text anywhere on the page ({MOD}T)")
        self.text_toggle.set_child(Adw.ButtonContent(icon_name="insert-text-symbolic", label="Add Text"))
        self.text_toggle.connect("toggled", self._on_text_tool)
        header.pack_start(self.text_toggle)

        menu = Gio.Menu()
        menu.append("Open…", "win.open")
        menu.append("Save a Copy…", "win.save")
        menu.append("Close Document", "win.close-doc")
        section = Gio.Menu()
        section.append("Keyboard Shortcuts", "win.show-help-overlay")
        section.append(f"About {APP_NAME}", "app.about")
        menu.append_section(None, section)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Main menu", primary=True))

        toggle = Gtk.ToggleButton(icon_name="sidebar-show-right-symbolic",
                                  tooltip_text="Signature panel (F9)")
        self.split.bind_property("show-sidebar", toggle, "active",
                                 GObject.BindingFlags.BIDIRECTIONAL
                                 | GObject.BindingFlags.SYNC_CREATE)
        header.pack_end(toggle)
        save = Gtk.Button(icon_name="document-save-symbolic", action_name="win.save",
                          tooltip_text=f"Save a copy with your changes ({MOD}S)")
        header.pack_end(save)
        view.add_top_bar(header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)

        empty = Adw.StatusPage(
            icon_name="x-office-document-symbolic",
            title="Open a Document",
            description="Choose a PDF to fill in and sign, or drop one here.",
        )
        btn = Gtk.Button(label="Open PDF…", action_name="win.open", halign=Gtk.Align.CENTER)
        btn.add_css_class("pill")
        btn.add_css_class("suggested-action")
        empty.set_child(btn)
        self.stack.add_named(empty, "empty")

        overlay = Gtk.Overlay()
        overlay.add_css_class("canvas")
        self.page_view = PageView()
        self.page_view.text_size = float(self.settings.get("text_size", 11))
        self.page_view.connect("placement-changed", lambda *_: self._refresh_state())
        self.page_view.connect("edits-changed", lambda *_: self._refresh_state())
        self.page_view.connect("tool-done", lambda *_: self.text_toggle.set_active(False))
        self.page_view.connect("text-selected", self._on_text_selected)
        self.scroller = Gtk.ScrolledWindow(child=self.page_view)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        scroll.connect("scroll", self._on_scroll)
        self.scroller.add_controller(scroll)
        overlay.set_child(self.scroller)

        self.hint = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER, valign=Gtk.Align.START,
                            margin_top=14)
        self.hint.add_css_class("osd")
        self.hint.add_css_class("hint-pill")
        self.hint_label = Gtk.Label()
        self.hint_button = Gtk.Button(label="Go to Page")
        self.hint_button.add_css_class("flat")
        self.hint_button.connect("clicked", self._go_to_signature)
        self.size_spin = Gtk.SpinButton.new_with_range(6, 48, 1)
        self.size_spin.set_value(self.page_view.text_size)
        self.size_spin.set_tooltip_text("Text size (pt)")
        self.size_spin.connect("value-changed", self._on_text_size)
        self.hint.append(self.hint_label)
        self.hint.append(self.size_spin)
        self.hint.append(self.hint_button)
        overlay.add_overlay(self.hint)

        nav = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.END, margin_bottom=16)
        nav.add_css_class("osd")
        nav.add_css_class("page-nav")
        prev = Gtk.Button(icon_name="go-previous-symbolic", action_name="win.prev-page",
                          tooltip_text="Previous page (Page Up)")
        nxt = Gtk.Button(icon_name="go-next-symbolic", action_name="win.next-page",
                         tooltip_text="Next page (Page Down)")
        for b in (prev, nxt):
            b.add_css_class("flat")
            b.add_css_class("circular")
        self.page_label = Gtk.Label()
        zoom_out = Gtk.Button(icon_name="zoom-out-symbolic", action_name="win.zoom-out",
                              tooltip_text=f"Zoom out ({MOD}−)")
        self.zoom_fit = Gtk.Button(icon_name="zoom-fit-best-symbolic", action_name="win.zoom-fit",
                                   tooltip_text=f"Fit page ({MOD}0)")
        zoom_in = Gtk.Button(icon_name="zoom-in-symbolic", action_name="win.zoom-in",
                             tooltip_text=f"Zoom in ({MOD}+)")
        for b in (zoom_out, self.zoom_fit, zoom_in):
            b.add_css_class("flat")
            b.add_css_class("circular")
        self.page_box = Gtk.Box()
        self.page_box.append(prev)
        self.page_box.append(self.page_label)
        self.page_box.append(nxt)
        self.page_box.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL,
                                           margin_top=8, margin_bottom=8, margin_start=4, margin_end=4))
        nav.append(self.page_box)
        nav.append(zoom_out)
        nav.append(self.zoom_fit)
        nav.append(zoom_in)
        self.page_nav = nav
        overlay.add_overlay(nav)

        self.stack.add_named(overlay, "doc")
        view.set_content(self.stack)
        return view

    def _build_sidebar(self):
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Sign"))
        view.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24,
                      margin_top=6, margin_bottom=18, margin_start=12, margin_end=12)

        # What is already in the document (signatures, attachments, ...)
        self.doc_group = Adw.PreferencesGroup(title="This Document")
        self._doc_rows: list[Gtk.Widget] = []
        box.append(self.doc_group)

        # Certificates
        self.cert_group = Adw.PreferencesGroup(title="Certificate")
        self._cert_rows: list[Gtk.Widget] = []
        box.append(self.cert_group)

        # Signature text
        group = Adw.PreferencesGroup(
            title="Signature Text",
            description="{name} and {date} are filled in for you.",
        )
        reset = Gtk.Button(icon_name="edit-undo-symbolic", tooltip_text="Restore default text",
                           valign=Gtk.Align.CENTER)
        reset.add_css_class("flat")
        reset.connect("clicked", lambda *_: self.text_buffer.set_text(signing.DEFAULT_TEMPLATE))
        group.set_header_suffix(reset)

        self.text_buffer = Gtk.TextBuffer(text=self.settings["template"])
        self.text_buffer.connect("changed", lambda *_: self._on_appearance_changed())
        text = Gtk.TextView(buffer=self.text_buffer, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                            accepts_tab=False, height_request=64)
        text.add_css_class("stamp-text")
        text.update_property([Gtk.AccessibleProperty.LABEL], ["Signature text"])
        frame = Gtk.Frame(child=text)
        frame.add_css_class("stamp-frame")
        group.add(frame)
        box.append(group)

        # Picture beside the text
        group = Adw.PreferencesGroup(
            title="Picture",
            description="Optional. A scanned signature, a logo or a seal, shown left of the text.",
        )
        self.picture_row = Adw.ActionRow()
        # At most 140 x 40 px however big the picture is: Gtk.Picture asks for
        # its full size, so clamp it both ways.
        self.picture_thumb = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
        self.picture_thumb_box = Adw.Clamp(
            orientation=Gtk.Orientation.VERTICAL, maximum_size=40, tightening_threshold=40,
            child=Adw.Clamp(maximum_size=140, tightening_threshold=140, child=self.picture_thumb),
            hexpand=True, halign=Gtk.Align.START, valign=Gtk.Align.CENTER,
            margin_top=6, margin_bottom=6)
        self.picture_row.add_prefix(self.picture_thumb_box)
        self.picture_remove = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove picture",
                                         valign=Gtk.Align.CENTER)
        self.picture_remove.add_css_class("flat")
        self.picture_remove.connect("clicked", lambda *_: self._remove_picture())
        self.picture_choose = Gtk.Button(valign=Gtk.Align.CENTER)
        self.picture_choose.connect("clicked", lambda *_: self._choose_picture())
        self.picture_row.add_suffix(self.picture_remove)
        self.picture_row.add_suffix(self.picture_choose)
        group.add(self.picture_row)
        box.append(group)
        self._refresh_picture_row()

        group = Adw.PreferencesGroup()
        now = datetime.now()
        fmts = [fmt for fmt, _ in signing.DATE_FORMATS]
        self.date_row = Adw.ComboRow(
            title="Date format",
            model=Gtk.StringList.new([now.strftime(fmt) for fmt in fmts]),
        )
        if self.settings["date_format"] in fmts:
            self.date_row.set_selected(fmts.index(self.settings["date_format"]))
        self.date_row.connect("notify::selected", lambda *_: self._on_appearance_changed())
        group.add(self.date_row)

        self.border_row = Adw.SwitchRow(title="Border", active=self.settings["border"])
        self.border_row.connect("notify::active", lambda *_: self._on_appearance_changed())
        group.add(self.border_row)
        box.append(group)

        group = Adw.PreferencesGroup(
            title="Details",
            description="Optional. Saved inside the signature, not printed on the page.",
        )
        self.reason_row = Adw.EntryRow(title="Reason", text=self.settings["reason"])
        self.location_row = Adw.EntryRow(title="Location", text=self.settings["location"])
        group.add(self.reason_row)
        group.add(self.location_row)
        box.append(group)

        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        scroller.set_child(Adw.Clamp(child=box, maximum_size=440))
        view.set_content(scroller)

        bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        bar.add_css_class("sign-bar")
        self.sign_button = Gtk.Button(label="Sign Document…", action_name="win.sign")
        self.sign_button.add_css_class("pill")
        self.sign_button.add_css_class("suggested-action")
        self.status_label = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.status_label.add_css_class("dim-label")
        self.status_label.add_css_class("caption")
        bar.append(self.sign_button)
        bar.append(self.status_label)
        view.add_bottom_bar(bar)
        return view

    def _install_actions(self):
        app = self.get_application()

        def add(name, cb, accels=()):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_: cb())
            self.add_action(action)
            if accels:
                app.set_accels_for_action(f"win.{name}", list(accels))
            return action

        add("open", self._choose_pdf, ["<Primary>o"])
        self.a_save = add("save", self._save_copy, ["<Primary>s"])
        self.a_back = add("back", self._go_back, ["<Alt>Up", "<Alt>BackSpace"])
        self.a_close = add("close-doc", lambda: self._confirm_discard(self.close_document), ["<Primary>w"])
        self.a_sign = add("sign", self._sign, ["<Primary>Return"])
        self.a_prev = add("prev-page", lambda: self._go_page(-1), ["Page_Up", "<Alt>Left"])
        self.a_next = add("next-page", lambda: self._go_page(1), ["Page_Down", "<Alt>Right"])
        add("zoom-in", lambda: self._zoom(1.25), ["<Primary>plus", "<Primary>equal", "<Primary>KP_Add"])
        add("zoom-out", lambda: self._zoom(1 / 1.25), ["<Primary>minus", "<Primary>KP_Subtract"])
        add("zoom-fit", lambda: self.page_view.set_zoom(None), ["<Primary>0"])
        add("text-tool", lambda: self.text_toggle.set_active(not self.text_toggle.get_active()),
            ["<Primary>t"])
        add("toggle-sidebar", lambda: self.split.set_show_sidebar(not self.split.get_show_sidebar()), ["F9"])
        self.set_help_overlay(_shortcuts_window())
        app.set_accels_for_action("win.show-help-overlay", ["<Primary>question"])

    # ---- documents ------------------------------------------------------

    def _choose_pdf(self):
        def go():
            dialog = Gtk.FileDialog(title="Open PDF", modal=True)
            store, default = _pdf_filters()
            dialog.set_filters(store)
            dialog.set_default_filter(default)
            folder = self.settings.get("last_folder")
            if folder and Path(folder).is_dir():
                dialog.set_initial_folder(Gio.File.new_for_path(folder))

            def done(dlg, result):
                try:
                    f = dlg.open_finish(result)
                except GLib.Error:
                    return
                self._open_now(f.get_path())

            dialog.open(self, None, done)

        self._confirm_discard(go)

    def open_file(self, path: str | None):
        if path:
            self._confirm_discard(lambda: self._open_now(path))

    def _open_now(self, path: str, password: str | None = None,
                  parents: list | None = None, page: int = 0):
        """Show `path`. `parents` is the back stack for the new document:
        None for a document opened on its own, which clears it."""
        import pypdfium2 as pdfium

        name = Path(path).name
        try:
            # Read into memory: pdfium would keep the file open, and Windows
            # can't replace a file that is open (saving over the document).
            doc = pdfium.PdfDocument(Path(path).read_bytes(), password=password)
        except pdfium.PdfiumError as e:
            if "password" in str(e).lower():
                self._ask_pdf_password(path, retry=password is not None, parents=parents)
            else:
                self._alert("Couldn't Open the Document", f"{name}: {e}")
            return
        except OSError as e:
            self._alert("Couldn't Open the Document", f"{name}: {e.strerror}")
            return
        if len(doc) == 0:
            self._toast("This PDF has no pages")
            doc.close()
            return

        self.text_toggle.set_active(False)
        if self.pdf is not None:
            self.pdf.close()
        self.pdf = doc
        self.pdf_path = Path(path)
        self.pdf_password = password
        self._parents = list(parents or [])
        self.info = None
        if not self._parents:  # not the attachment cache
            self.settings["last_folder"] = str(self.pdf_path.parent)
        self.page_view.set_document(doc)
        if page:
            self.page_view.set_page(min(page, len(doc) - 1))
        self.stack.set_visible_child_name("doc")
        self.page_view.grab_focus()
        self._refresh_document_group()
        self._refresh_state()
        self._analyse()

    def _analyse(self):
        self._analysis_token += 1
        token = self._analysis_token
        path, password = self.pdf_path, self.pdf_password

        def work():
            try:
                info = document.analyse(path.read_bytes(), password)
            except document.PasswordRequired:
                info = document.DocumentInfo(error="This PDF needs a password")
            except Exception as e:  # never let analysis take the window down
                info = document.DocumentInfo(error=str(e))
            GLib.idle_add(done, info)

        def done(info):
            if token != self._analysis_token or self.pdf is None:
                return
            self.info = info
            self.page_view.allow_text = info.can_add_text
            self.page_view.set_fields(info.fields)
            self._refresh_document_group()
            self._refresh_state()
            if info.error:
                self._toast("Some parts of this PDF couldn't be read. Signing may not work.")

        threading.Thread(target=work, daemon=True).start()

    def _ask_pdf_password(self, path: str, retry: bool, parents: list | None = None):
        dialog = Adw.AlertDialog(
            heading="Password Protected",
            body=("Wrong password. Try again." if retry
                  else f"“{Path(path).name}” is protected. Enter its password to open it."),
        )
        entry = Gtk.PasswordEntry(show_peek_icon=True, activates_default=True)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("open", "Open")
        dialog.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("open")
        dialog.set_close_response("cancel")

        def on_response(_d, response):
            if response == "open":
                pw = entry.get_text()
                GLib.idle_add(lambda: self._open_now(path, pw, parents) and False)

        dialog.connect("response", on_response)
        dialog.present(self)
        entry.grab_focus()

    def close_document(self):
        if self.pdf is None:
            return
        self.text_toggle.set_active(False)
        self.page_view.set_document(None)
        self.pdf.close()
        self.pdf = None
        self.pdf_path = None
        self.pdf_password = None
        self._parents = []
        self.info = None
        self.stack.set_visible_child_name("empty")
        self._refresh_document_group()
        self._refresh_state()

    def _confirm_discard(self, then):
        if self.pdf is None or not self.page_view.has_edits:
            then()
            return
        dialog = Adw.AlertDialog(
            heading="Discard Changes?",
            body="The text and form fields you filled in haven't been saved.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("discard", "Discard")
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, r: then() if r == "discard" else None)
        dialog.present(self)

    def _go_back(self):
        if not self._parents:
            return
        *rest, (path, password, page) = self._parents
        self._confirm_discard(lambda: self._open_now(str(path), password, rest, page))

    def _go_page(self, delta):
        if self.pdf is None:
            return
        self.page_view.set_page(self.page_view.page_index + delta)
        self._refresh_state()

    def _go_to_signature(self, *_):
        p = self.page_view.placement
        if p is not None:
            self.page_view.set_page(p.page_index)
            self._refresh_state()

    def _zoom(self, factor):
        if self.pdf is not None:
            self.page_view.set_zoom(self.page_view.current_scale * factor)

    def _on_scroll(self, ctl, _dx, dy):
        state = ctl.get_current_event_state()
        if not state & Gdk.ModifierType.CONTROL_MASK or self.pdf is None:
            return False
        self._zoom(1 / 1.1 if dy > 0 else 1.1)
        return True

    def _on_text_tool(self, button):
        active = button.get_active()
        self.page_view.set_tool("text" if active else "sign")
        self._refresh_state()

    def _on_text_size(self, spin):
        if getattr(self, "_syncing_size", False):
            return
        self.page_view.text_size = spin.get_value()
        self.settings["text_size"] = spin.get_value()
        self.page_view.resize_selected_text(spin.get_value())

    def _on_text_selected(self, _pv, size):
        # Show the selected box's size, without resizing anything.
        self._syncing_size = True
        self.size_spin.set_value(size)
        self._syncing_size = False

    # ---- what the document contains ------------------------------------

    def _refresh_document_group(self):
        for row in self._doc_rows:
            self.doc_group.remove(row)
        self._doc_rows = []
        info = self.info

        def add(row):
            self.doc_group.add(row)
            self._doc_rows.append(row)

        if info is not None:
            level = info.certification_level
            if level:
                text = {
                    1: "No changes allowed. It can't be signed.",
                    2: "Allows filling in fields and signing its signature fields.",
                    3: "Allows filling in fields, signing and comments.",
                }.get(level, "")
                row = Adw.ActionRow(title="Certified document", subtitle=text)
                row.add_prefix(Gtk.Image(icon_name="security-high-symbolic"))
                add(row)

            for sig in info.signatures:
                tip = ("This checks that the signed content is unchanged. "
                       "It does not check whether the signer's certificate is trusted.")
                if sig.intact is False:
                    state, icon = "Signature is broken", "dialog-warning-symbolic"
                elif sig.modified_after:
                    # pyHanko could not classify a later revision as an allowed
                    # change. The signed bytes themselves are intact.
                    state, icon = "Signed content intact · later changes not verified", \
                        "security-medium-symbolic"
                    tip = ("The signed content is unchanged, but the document was updated after "
                           "this signature in a way LibreFirma can't classify. Adobe Reader can "
                           "tell whether those changes are allowed. " + tip.split(". ", 1)[1])
                elif sig.intact:
                    state, icon = "Unchanged since signing", "emblem-ok-symbolic"
                else:
                    state, icon = "Couldn't be checked", "dialog-question-symbolic"
                kind = "Certified" if sig.certifying else "Signed"
                row = Adw.ActionRow(
                    title=_esc(sig.signer),
                    subtitle=_esc(f"{kind} {_date(sig.signed_at)}\n{state}"),
                    tooltip_text=tip,
                )
                row.add_prefix(Gtk.Image(icon_name=icon))
                add(row)

            if info.xfa_only:
                row = Adw.ActionRow(
                    title="XFA form",
                    subtitle="This form needs Adobe Reader to be filled in. You can still sign it.",
                )
                row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
                add(row)
            elif info.is_portfolio:
                row = Adw.ActionRow(title="PDF portfolio",
                                    subtitle="The documents it contains are listed below.")
                row.add_prefix(Gtk.Image(icon_name="folder-documents-symbolic"))
                add(row)

            for att in info.attachments:
                sub = " · ".join(x for x in (att.description, _size(att.size)) if x)
                # Long file names and descriptions are common (apostilles):
                # keep them to a line or two and show the rest on hover.
                row = Adw.ActionRow(title=_esc(att.name), subtitle=_esc(sub),
                                    title_lines=1, subtitle_lines=2,
                                    tooltip_text=f"{att.name}\n{sub}" if sub else att.name)
                row.add_prefix(Gtk.Image(icon_name="mail-attachment-symbolic"))
                if att.data is not None:
                    is_pdf = Path(att.name).suffix.lower() == ".pdf"
                    row.set_activatable(True)
                    row.connect("activated", lambda _r, a=att: self._open_attachment(a))
                    save_b = Gtk.Button(icon_name="document-save-as-symbolic",
                                        valign=Gtk.Align.CENTER, tooltip_text="Save a copy…")
                    save_b.add_css_class("flat")
                    save_b.connect("clicked", lambda _b, a=att: self._save_attachment(a))
                    row.add_suffix(save_b)
                    row.add_suffix(Gtk.Image(
                        icon_name="go-next-symbolic" if is_pdf else "adw-external-link-symbolic",
                        tooltip_text="Open in LibreFirma" if is_pdf else "Open"))
                add(row)

        self.doc_group.set_visible(bool(self._doc_rows))

    def _attachment_path(self, att) -> Path:
        folder = cache_dir() / "attachments"
        folder.mkdir(parents=True, exist_ok=True)
        safe = Path(att.name).name or "attachment"
        path = folder / safe
        path.write_bytes(att.data)
        return path

    def _open_attachment(self, att):
        path = self._attachment_path(att)
        if path.suffix.lower() == ".pdf":
            parents = self._parents + [(self.pdf_path, self.pdf_password, self.page_view.page_index)]
            self._confirm_discard(lambda: self._open_now(str(path), None, parents))
        else:
            self._launch(path)

    def _save_attachment(self, att):
        dialog = Gtk.FileDialog(title="Save Attachment", modal=True)
        dialog.set_initial_name(Path(att.name).name or "attachment")
        if self.pdf_path:
            dialog.set_initial_folder(Gio.File.new_for_path(str(self.pdf_path.parent)))

        def done(dlg, result):
            try:
                f = dlg.save_finish(result)
            except GLib.Error:
                return
            Path(f.get_path()).write_bytes(att.data)
            self._toast(f"Saved {Path(f.get_path()).name}")

        dialog.save(self, None, done)

    # ---- certificates ---------------------------------------------------

    def _refresh_certificates(self):
        for row in self._cert_rows:
            self.cert_group.remove(row)
        self._cert_rows = []

        def add(row):
            self.cert_group.add(row)
            self._cert_rows.append(row)

        items = self.store.all()
        active = self.store.active
        group_btn = None
        for c in items:
            until = c.expiry.astimezone().strftime("%d/%m/%Y")
            state = "Expired" if c.expired else f"valid until {until}"
            where = "Smart card · " if c.smartcard else ""
            row = Adw.ActionRow(title=_esc(c.holder_name),
                                subtitle=_esc(f"{where}{c.issuer} · {state}"))
            check = Gtk.CheckButton(active=active is not None and c.id == active.id,
                                    valign=Gtk.Align.CENTER)
            if group_btn is None:
                group_btn = check
            else:
                check.set_group(group_btn)
            check.connect("toggled", lambda b, cid=c.id: b.get_active() and self._select_cert(cid))
            row.add_prefix(check)
            row.set_activatable_widget(check)
            if len(items) == 1:
                check.set_visible(False)
                row.add_prefix(Gtk.Image(
                    icon_name="auth-smartcard-symbolic" if c.smartcard else "dialog-password-symbolic"))

            if c.from_windows:
                row.set_tooltip_text(
                    "On your smart card. Windows asks for its PIN when you sign."
                    if c.smartcard else "Installed in Windows")
            else:
                remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                    tooltip_text="Remove this certificate from LibreFirma")
                remove.add_css_class("flat")
                remove.connect("clicked", lambda _b, cc=c: self._confirm_remove_cert(cc))
                row.add_suffix(remove)
            add(row)

        legacy = self.settings.legacy_certificate
        if legacy and not items and Path(legacy).is_file():
            row = Adw.ActionRow(title=_esc(Path(legacy).name),
                                subtitle="Used in Sello, this app's earlier version")
            row.add_prefix(Gtk.Image(icon_name="dialog-password-symbolic"))
            btn = Gtk.Button(label="Add", valign=Gtk.Align.CENTER)
            btn.add_css_class("suggested-action")
            btn.connect("clicked", lambda *_: self._ask_cert_password(Path(legacy), adding=True))
            row.add_suffix(btn)
            add(row)

        row = Adw.ActionRow(title="Add Certificate…", activatable=True,
                            subtitle="A .p12 or .pfx file" if not items else None)
        row.add_prefix(Gtk.Image(icon_name="list-add-symbolic"))
        row.connect("activated", lambda *_: self._choose_certificate())
        add(row)
        self.cert_group.set_description(self._system_hint(items))
        self._refresh_stamp()

    def _system_hint(self, items) -> str | None:
        """On Windows, say where a missing DNIe certificate would come from."""
        if not self.store.system_supported or any(c.from_windows for c in items):
            return None
        from . import wincert

        state = wincert.smartcard_state()
        if state == "card":
            return ("A smart card is inserted but Windows shows no signing certificate "
                    "on it. The first time, Windows Update installs the card's driver: "
                    "keep the card in and stay online for a minute.")
        if state == "empty":
            return "Insert your DNIe or smart card to sign with it."
        return "Certificates installed in Windows and smart cards such as the DNIe show up here."

    def _on_active_changed(self, *_):
        # A smart card may have been inserted or removed meanwhile.
        if self.is_active() and self.store.refresh_system():
            self._refresh_certificates()
            self._refresh_state()

    def _select_cert(self, cert_id):
        self.store.set_active(cert_id)
        self._refresh_stamp()
        self._refresh_state()

    def _confirm_remove_cert(self, c):
        dialog = Adw.AlertDialog(
            heading="Remove Certificate?",
            body=(f"LibreFirma will delete its copy of “{c.holder_name}” and the saved "
                  "password. Your original .p12/.pfx file is not touched."),
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")

        def on_response(_d, r):
            if r == "remove":
                self.store.remove(c.id)
                self._refresh_certificates()
                self._refresh_state()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _choose_certificate(self):
        dialog = Gtk.FileDialog(title="Add Certificate", modal=True)
        store, default = _cert_filters()
        dialog.set_filters(store)
        dialog.set_default_filter(default)

        def done(dlg, result):
            try:
                f = dlg.open_finish(result)
            except GLib.Error:
                return
            self._ask_cert_password(Path(f.get_path()), adding=True)

        dialog.open(self, None, done)

    def _ask_cert_password(self, path_or_id, adding: bool, error: str | None = None, then=None):
        """Password prompt for adding a certificate file (adding=True, path)
        or unlocking a stored one (adding=False, certificate id)."""
        if adding:
            heading, label = "Add Certificate", f"Enter the password for “{path_or_id.name}”."
        else:
            stored = self.store.get(path_or_id)
            heading = "Unlock Certificate"
            label = f"Enter the password for {stored.holder_name}’s certificate."
        dialog = Adw.AlertDialog(heading=heading, body=error or label)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        entry = Gtk.PasswordEntry(show_peek_icon=True, activates_default=True)
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["Certificate password"])
        box.append(entry)
        remember = Gtk.CheckButton(label="Remember password", active=True)
        if self.store.keyring_available:
            where = ("Windows Credential Manager" if WINDOWS else
                     "your macOS keychain" if MACOS else "your system keyring")
            remember.set_tooltip_text(f"Kept in {where}, so you won't be asked again.")
        else:
            remember.set_label("Remember until LibreFirma closes")
        box.append(remember)
        dialog.set_extra_child(box)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", "Add" if adding else "Unlock")
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("ok")
        dialog.set_close_response("cancel")

        def on_response(_d, response):
            if response != "ok":
                return
            password = entry.get_text()
            entry.set_text("")
            keep = remember.get_active() and self.store.keyring_available
            try:
                if adding:
                    stored = self.store.add(path_or_id, password, keep)
                    cert = self.store.loaded(stored.id)
                else:
                    cert = self.store.unlock_with_password(path_or_id, password, keep)
            except certs.WrongPassword:
                GLib.idle_add(lambda: self._ask_cert_password(
                    path_or_id, adding, "Wrong password. Try again.", then) and False)
                return
            except certs.CertificateError as e:
                self._alert("Couldn't Use This Certificate", str(e))
                return
            if adding:
                self.settings.legacy_certificate = None
                self._refresh_certificates()
                self._refresh_state()
                if cert.expired:
                    self._toast("This certificate has expired. Signatures made with it won't be valid.")
            if then:
                then(cert)

        dialog.connect("response", on_response)
        dialog.present(self)
        entry.grab_focus()

    def _with_certificate(self, then):
        """Get the active certificate unlocked, asking for the password only
        if the keyring doesn't have it."""
        active = self.store.active
        if active is None:
            return

        def unlocked(cert, reason):
            if cert is not None:
                then(cert)
            elif reason == "no-password":
                self._ask_cert_password(active.id, adding=False, then=then)
            elif reason == "wrong-password":
                self._ask_cert_password(
                    active.id, adding=False, then=then,
                    error="The saved password no longer works. Enter it again.")
            else:
                self._alert("Couldn't Use This Certificate", reason)
            return GLib.SOURCE_REMOVE

        self.store.unlock_async(active.id, unlocked)

    # ---- appearance -----------------------------------------------------

    def _template(self) -> str:
        start, end = self.text_buffer.get_bounds()
        return self.text_buffer.get_text(start, end, False)

    def _date_format(self) -> str:
        return signing.DATE_FORMATS[self.date_row.get_selected()][0]

    def _stamp_text(self) -> str:
        active = self.store.active
        name = active.holder_name if active else PLACEHOLDER_NAME
        return signing.resolve_text(self._template(), name, self._date_format())

    def _on_appearance_changed(self):
        self.settings["template"] = self._template()
        self.settings["date_format"] = self._date_format()
        self.settings["border"] = self.border_row.get_active()
        self._refresh_stamp()
        self._refresh_state()

    def _refresh_stamp(self):
        if hasattr(self, "page_view") and hasattr(self, "border_row"):
            self.page_view.set_stamp(self._stamp_text(), self.border_row.get_active(), self.picture)

    # ---- picture --------------------------------------------------------

    def _refresh_picture_row(self):
        has = self.picture is not None
        self.picture_thumb.set_paintable(_texture(self.picture) if has else None)
        if has:  # keep the thumbnail's shape at 40 px high
            w = min(140, max(16, round(40 * self.picture.width / self.picture.height)))
            self.picture_thumb.set_size_request(w, round(w * self.picture.height / self.picture.width))
        self.picture_thumb_box.set_visible(has)
        self.picture_row.set_title("" if has else "No picture")
        self.picture_row.set_subtitle("" if has else "A PNG with a transparent background looks best")
        self.picture_row.set_tooltip_text(
            f"Signature picture, {self.picture.width} × {self.picture.height} pixels" if has else None)
        self.picture_remove.set_visible(has)
        self.picture_choose.set_label("Change…" if has else "Choose…")

    def _choose_picture(self):
        dialog = Gtk.FileDialog(title="Choose a Picture", modal=True)
        store, default = _picture_filters()
        dialog.set_filters(store)
        dialog.set_default_filter(default)

        def done(dlg, result):
            try:
                f = dlg.open_finish(result)
            except GLib.Error:
                return
            try:
                self.picture = picture.import_file(f.get_path())
            except picture.PictureError as e:
                self._alert("Couldn't Use the Picture", str(e))
                return
            self._picture_changed()

        dialog.open(self, None, done)

    def _remove_picture(self):
        picture.remove()
        self.picture = None
        self._picture_changed()
        self._toast("Picture removed")

    def _picture_changed(self):
        self._refresh_picture_row()
        self._refresh_stamp()
        self._refresh_state()

    # ---- state ----------------------------------------------------------

    def _refresh_state(self):
        has_doc = self.pdf is not None
        pv = self.page_view
        placement = pv.placement if has_doc else None
        has_text = bool(self._template().strip()) or self.picture is not None
        info = self.info
        text_mode = pv.tool == "text"

        if has_doc:
            n = pv.n_pages
            name = self.pdf_path.name
            self.title.set_title(("• " if pv.has_edits else "") + name)
            pages = f"{n} page" if n == 1 else f"{n} pages"
            if self._parents:
                parent = self._parents[-1][0].name
                self.title.set_subtitle(f"Attached to {parent} · {pages}")
                self.back_btn.set_tooltip_text(f"Back to {parent} ({'⌥' if MACOS else 'Alt+'}↑)")
            else:
                self.title.set_subtitle(pages)
            idx = pv.page_index
            self.page_label.set_label(f"{idx + 1} / {n}")
            self.page_box.set_visible(n > 1)
            self.page_nav.set_visible(True)
            self.a_prev.set_enabled(idx > 0)
            self.a_next.set_enabled(idx < n - 1)
        else:
            self.title.set_title(APP_NAME)
            self.title.set_subtitle("")
            self.page_nav.set_visible(False)
            self.a_prev.set_enabled(False)
            self.a_next.set_enabled(False)
        self.a_close.set_enabled(has_doc)
        self.back_btn.set_visible(bool(has_doc and self._parents))
        self.a_back.set_enabled(bool(has_doc and self._parents))
        can_edit = has_doc and info is not None and info.error is None
        self.a_save.set_enabled(bool(can_edit and pv.has_edits and not self._busy))
        self.text_toggle.set_sensitive(bool(can_edit and info.can_add_text))
        if can_edit and not info.can_add_text:
            self.text_toggle.set_tooltip_text(
                "This document is certified: adding text would invalidate the certification")
        else:
            self.text_toggle.set_tooltip_text(f"Add text anywhere on the page ({MOD}T)")

        # Floating hint over the page.
        self.size_spin.set_visible(text_mode)
        self.hint_button.set_visible(False)
        if not has_doc:
            self.hint.set_visible(False)
        elif text_mode:
            self.hint_label.set_label("Click to add text · Esc when done · Size")
            self.hint.set_visible(True)
        elif placement is None:
            empties = pv.empty_signature_fields()
            if empties:
                self.hint_label.set_label("Click a signature field, or anywhere else on the page")
            else:
                self.hint_label.set_label("Click where the signature should go")
            self.hint.set_visible(True)
        elif placement.page_index != pv.page_index:
            self.hint_label.set_label(f"Signature is on page {placement.page_index + 1}")
            self.hint_button.set_visible(True)
            self.hint.set_visible(True)
        else:
            self.hint.set_visible(False)

        ready = False
        if not has_doc:
            status = "Open a PDF to start."
        elif info is not None and info.certification_level == 1:
            status = "This document is certified with no changes allowed."
        elif self.store.active is None:
            status = "Add a certificate to sign with."
        elif placement is None:
            status = "Click on the page to place the signature."
        elif not has_text:
            status = "Write some signature text or add a picture."
        else:
            ready = True
            if placement.field_name:
                status = f"Signing into the field “{placement.field_name}”."
            else:
                status = f"Signature on page {placement.page_index + 1}. Drag to move, corner to resize."
        if self._busy:
            ready = False
        self.status_label.set_label(status)
        self.a_sign.set_enabled(ready)

    # ---- saving and signing --------------------------------------------

    def _ask_destination(self, title, suffix, then):
        dialog = Gtk.FileDialog(title=title, modal=True)
        store, default = _pdf_filters()
        dialog.set_filters(store)
        dialog.set_default_filter(default)
        dialog.set_initial_folder(Gio.File.new_for_path(str(self.pdf_path.parent)))
        stem = self.pdf_path.stem
        for old in ("-signed", "-filled"):
            if stem.endswith(old):
                stem = stem[: -len(old)]
        dialog.set_initial_name(f"{stem}-{suffix}.pdf")

        def done(dlg, result):
            try:
                f = dlg.save_finish(result)
            except GLib.Error:
                return
            dest = Path(f.get_path())
            if dest.suffix.lower() != ".pdf":
                dest = dest.with_name(dest.name + ".pdf")
            then(dest)

        dialog.save(self, None, done)

    def _save_copy(self):
        if not (self.pdf and self.page_view.has_edits):
            return
        self._ask_destination("Save a Copy", "filled", lambda dest: self._run(dest, cert=None))

    def _sign(self):
        if not (self.pdf and self.page_view.placement and self.store.active):
            return
        info = self.info
        placement = self.page_view.placement
        if info is not None and info.certification_level == 2 and not placement.field_name:
            dialog = Adw.AlertDialog(
                heading="Sign a Certified Document?",
                body=("This document was certified by its author, as apostilles are. "
                      "Adding a new signature here will make PDF readers report that the "
                      "certification was broken.\n\nIf you need to sign the document it "
                      "certifies, open it from the attachments and sign that instead."),
            )
            dialog.add_response("cancel", "Cancel")
            dialog.add_response("sign", "Sign Anyway")
            dialog.set_response_appearance("sign", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_close_response("cancel")
            dialog.connect("response", lambda _d, r: self._sign_step2() if r == "sign" else None)
            dialog.present(self)
            return
        self._sign_step2()

    def _sign_step2(self):
        self._with_certificate(
            lambda cert: self._ask_destination("Save Signed Document", "signed",
                                               lambda dest: self._run(dest, cert)))

    def _run(self, dest: Path, cert):
        """Apply edits (and a signature if `cert` is given) and write `dest`."""
        src = self.pdf_path
        password = self.pdf_password
        pv = self.page_view
        values = pv.changed_values()
        texts = [document.FreeText(t.page_index, t.rect(), t.text, t.size) for t in pv.text_items()]
        geometry = pv.page_geometry()
        placement = pv.placement
        text = self._stamp_text()
        options = dict(
            border=self.border_row.get_active(),
            reason=self.reason_row.get_text().strip(),
            location=self.location_row.get_text().strip(),
        )
        self.settings["reason"] = options["reason"]
        self.settings["location"] = options["location"]
        if cert is not None:
            text = signing.resolve_text(self._template(), cert.holder_name, self._date_format())
            options["signer_name"] = cert.holder_name
            options["picture"] = self.picture

        if cert is not None and hasattr(cert.signer, "hwnd"):
            cert.signer.hwnd = _native_handle(self)  # owner of Windows' PIN prompt

        self._busy = True
        self.sign_button.set_label("Signing…" if cert else "Saving…")
        self._refresh_state()

        def work():
            try:
                data = src.read_bytes()
                data = document.apply_edits(data, values, texts, geometry, password)
                if cert is not None:
                    data = signing.sign_bytes(data, cert.signer, placement, text,
                                              password=password, **options)
                signing.write_atomic(dest, data)
                err = None
            except (signing.SigningError, document.DocumentError) as e:
                err = str(e)
            except certs.CertificateError as e:  # Windows key: cancelled PIN, no card...
                err = str(e)
            except Exception as e:  # keep the UI alive whatever pyHanko throws
                err = f"{e.__class__.__name__}: {e}"
            GLib.idle_add(finished, err)

        def finished(err):
            self._busy = False
            self.sign_button.set_label("Sign Document…")
            self._refresh_state()
            if err == "Signing was cancelled":
                self._toast(err)
                return
            if err:
                self._alert("Couldn't Sign the Document" if cert else "Couldn't Save", err)
                return
            # Show the result: the saved file becomes the open document.
            self._open_now(str(dest), password)
            toast = Adw.Toast(title=_esc(f"{'Signed and saved' if cert else 'Saved'} as {dest.name}"),
                              button_label="Show in Folder", timeout=8)
            toast.connect("button-clicked", lambda *_: self._show_in_folder(dest))
            self.toasts.add_toast(toast)

        threading.Thread(target=work, daemon=True).start()

    def _launch(self, path: Path):
        if WINDOWS:
            try:
                os.startfile(str(path))
            except OSError as e:
                self._alert("Couldn't Open the File", f"{path.name}: {e.strerror}")
            return
        if MACOS:
            subprocess.Popen(["open", str(path)])
            return
        launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(path)))
        launcher.launch(self, None, lambda l, r: _ignore(l.launch_finish, r))

    def _show_in_folder(self, path: Path):
        if WINDOWS:
            subprocess.Popen(["explorer", "/select,", str(path)])
            return
        if MACOS:
            subprocess.Popen(["open", "-R", str(path)])  # reveal in Finder
            return
        launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(path)))
        launcher.open_containing_folder(self, None, lambda l, r: _ignore(l.open_containing_folder_finish, r))

    # ---- helpers --------------------------------------------------------

    def _toast(self, text: str):
        self.toasts.add_toast(Adw.Toast(title=_esc(text), timeout=6))

    def _alert(self, heading: str, body: str):
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("ok", "OK")
        dialog.present(self)

    def _on_close_request(self, *_):
        if self._closing_ok or self.pdf is None or not self.page_view.has_edits:
            self.save_settings()
            return False

        def discard():
            self._closing_ok = True
            self.close()

        self._confirm_discard(discard)
        return True

    def save_settings(self):
        self.settings["window_size"] = [self.get_width(), self.get_height()]
        self.settings["reason"] = self.reason_row.get_text().strip()
        self.settings["location"] = self.location_row.get_text().strip()
        self.settings.save()


def _native_handle(window) -> int:
    """The window's HWND on Windows, 0 elsewhere."""
    if not WINDOWS:
        return 0
    try:
        gi.require_version("GdkWin32", "4.0")
        from gi.repository import GdkWin32

        return int(GdkWin32.Win32Surface.get_handle(window.get_surface()) or 0)
    except Exception:
        import ctypes

        return int(ctypes.windll.user32.GetActiveWindow() or 0)


def _ignore(finish, result):
    try:
        finish(result)
    except GLib.Error:
        pass


def _shortcuts_window():
    rows = [
        ("Document", [("Open", "&lt;Primary&gt;o"), ("Save a copy", "&lt;Primary&gt;s"),
                      ("Sign", "&lt;Primary&gt;Return"), ("Close", "&lt;Primary&gt;w"),
                      ("Back to the document an attachment came from", "&lt;Alt&gt;Up"),
                      ("Previous / next page", "Page_Up Page_Down"),
                      ("Zoom in / out", "&lt;Primary&gt;plus &lt;Primary&gt;minus"),
                      ("Fit page", "&lt;Primary&gt;0")]),
        ("Editing", [("Add text", "&lt;Primary&gt;t"), ("Stop adding text", "Escape"),
                     ("Nudge signature", "Left Right Up Down"),
                     ("Nudge further", "&lt;Shift&gt;Left &lt;Shift&gt;Right"),
                     ("Remove signature box", "Delete")]),
        ("General", [("Show signature panel", "F9"),
                     ("Keyboard shortcuts", "&lt;Primary&gt;question"),
                     ("Quit", "&lt;Primary&gt;q")]),
    ]
    groups = ""
    for title, items in rows:
        shortcuts = "".join(
            '<child><object class="GtkShortcutsShortcut">'
            f'<property name="title">{t}</property><property name="accelerator">{a}</property>'
            "</object></child>" for t, a in items)
        groups += ('<child><object class="GtkShortcutsGroup">'
                   f'<property name="title">{title}</property>{shortcuts}</object></child>')
    xml = ('<interface><object class="GtkShortcutsWindow" id="w"><property name="modal">1</property>'
           '<child><object class="GtkShortcutsSection"><property name="section-name">main</property>'
           f"{groups}</object></child></object></interface>")
    return Gtk.Builder.new_from_string(xml, -1).get_object("w")


class Application(Adw.Application):
    def __init__(self):
        flags = Gio.ApplicationFlags.HANDLES_OPEN
        if WINDOWS or MACOS:
            # Uniqueness needs a D-Bus session bus, which Windows and macOS don't have;
            # GLib would try to start one and delay the launch.
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=APP_ID, flags=flags)
        GLib.set_application_name(APP_NAME)
        self.settings = Settings()

    def do_startup(self):
        Adw.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(APP_ID)
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        for name, cb, accels in (
            ("about", self._about, []),
            ("quit", self._quit, ["<Primary>q"]),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_a, cb=cb: cb())
            self.add_action(action)
            if accels:
                self.set_accels_for_action(f"app.{name}", accels)
        # Warm up the signing library so the first signature feels instant.
        threading.Thread(target=_preload, daemon=True).start()

    def _quit(self):
        win = self.get_active_window()
        if win is not None:
            win.close()
        else:
            self.quit()

    def _window(self) -> Window:
        win = self.get_active_window()
        if win is None:
            win = Window(self)
        return win

    def do_activate(self):
        self._window().present()

    def do_open(self, files, _n, _hint):
        win = self._window()
        win.present()
        if files:
            win.open_file(files[0].get_path())

    def do_shutdown(self):
        self.settings.save()
        Adw.Application.do_shutdown(self)

    def _about(self):
        about = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            version=VERSION,
            website=WEBSITE,
            issue_url=f"{WEBSITE}/issues",
            comments="Fill in and sign PDF documents with your digital certificate.",
            license_type=Gtk.License.MIT_X11,
            developer_name="LibreFirma contributors",
        )
        about.present(self.get_active_window())


def _preload():
    try:
        import pyhanko.sign.signers  # noqa: F401
        import pyhanko.stamp  # noqa: F401

        signing.find_font()
    except Exception:
        pass


def _log_to_file():
    """A windowed Windows app has no console: keep errors in a log file."""
    if sys.stderr is not None:
        return
    from .settings import data_dir

    try:
        folder = data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        log = open(folder / "librefirma.log", "w", encoding="utf-8", buffering=1)
    except OSError:
        return
    sys.stderr = sys.stdout = log
    import faulthandler

    faulthandler.enable(log)


def main(argv=None):
    if WINDOWS:
        _log_to_file()
    app = Application()
    return app.run(argv if argv is not None else sys.argv)
