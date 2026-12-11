"""The page canvas: shows one PDF page, hosts editable form fields and text
boxes on top of it, and lets the user place the signature."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GLib, GObject, Graphene, Gsk, Gtk, Pango, PangoCairo  # noqa: E402

from . import signing  # noqa: E402
from .document import FormField  # noqa: E402

PAD = 28  # px around the page
PAD_TOP = 60  # room for the floating hint
PAD_BOTTOM = 72  # room for the page navigation
DEFAULT_BOX = (200.0, 54.0)  # pt
DEFAULT_BOX_PICTURE = (280.0, 60.0)  # pt, room for a picture beside the text
MIN_BOX = (40.0, 16.0)  # pt
HANDLE_R = 6.0  # px


def _rgba(spec: str) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.parse(spec)
    return c


def _font_attrs(px: float) -> Pango.AttrList:
    attrs = Pango.AttrList()
    attrs.insert(Pango.attr_size_new_absolute(max(1, int(px * Pango.SCALE))))
    attrs.insert(Pango.attr_family_new(signing.font_family()))
    return attrs


def measure_text_pt(text: str, size: float) -> tuple[float, float]:
    """Size of `text` in points when set at `size` pt, for the PDF rectangle."""
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)
    cr = cairo.Context(surface)
    layout = PangoCairo.create_layout(cr)
    PangoCairo.context_set_resolution(layout.get_context(), 72)
    layout.set_font_description(Pango.FontDescription.from_string(f"{signing.font_family()} {size}"))
    layout.set_text(text or " ", -1)
    _ink, logical = layout.get_extents()
    return (logical.width / Pango.SCALE if text else 0.0), logical.height / Pango.SCALE


@dataclass
class TextItem:
    page_index: int
    u: float
    v: float
    size: float
    text: str = ""
    widget: Gtk.Widget | None = field(default=None, repr=False)

    def rect(self) -> tuple[float, float, float, float]:
        w, h = measure_text_pt(self.text, self.size)
        return (self.u, self.v, w + 4, h + 4)


@dataclass
class _Child:
    widget: Gtk.Widget
    rect: tuple[float, float, float, float]  # display points
    font_pt: float
    kind: str
    item: TextItem | None = None


class PageView(Gtk.Widget):
    """Draws a page fitted to the widget, with form widgets, text boxes and
    the movable signature box on top.

    All geometry is kept in PDF points relative to the displayed page's
    top-left corner and converted to pixels only for layout and drawing.
    """

    __gtype_name__ = "LibreFirmaPageView"
    __gsignals__ = {
        "placement-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "edits-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "tool-done": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # a text box got focus; carries its size in points
        "text-selected": (GObject.SignalFlags.RUN_FIRST, None, (float,)),
    }

    def __init__(self):
        super().__init__(hexpand=True, vexpand=True, focusable=True,
                         css_classes=["page-view"], overflow=Gtk.Overflow.HIDDEN)
        self.doc = None
        self.page_index = 0
        self.placement: signing.Placement | None = None
        self.stamp_text = ""
        self.border = True
        self.picture: signing.Picture | None = None
        self._picture_texture = None
        self.tool = "sign"  # or "text"
        self.text_size = 11.0
        self.allow_text = True
        self.zoom: float | None = None  # px per pt; None = fit the page

        self.fields: list[FormField] = []
        self.values: dict[str, str] = {}
        self._original: dict[str, str] = {}
        self.texts: list[TextItem] = []
        self.selected_text: TextItem | None = None
        self._children: list[_Child] = []
        self._pages: list[tuple] = []  # (display size, cropbox, rotation)

        self._page_size = (1.0, 1.0)
        self._texture = None
        self._texture_key = None
        self._rerender_id = 0
        self._drag = None
        self._hover = None

        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.add_controller(drag)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", lambda *_: self._set_hover(None))
        self.add_controller(motion)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

        self._family = signing.font_family()

    # ---- document -------------------------------------------------------

    def set_document(self, doc):
        self.doc = doc
        self.placement = None
        self.fields = []
        self.values = {}
        self._original = {}
        self.texts = []
        self.selected_text = None
        self._texture = None
        self._texture_key = None
        self._pages = []
        if doc is not None:
            for i in range(len(doc)):
                page = doc[i]
                self._pages.append((page.get_size(), page.get_cropbox(), page.get_rotation()))
                page.close()
        self.set_page(0)
        self._rebuild_children()
        self.queue_draw()

    def page_geometry(self) -> list[tuple]:
        """(cropbox, rotation) per page, as document.apply_edits wants."""
        return [(crop, rot) for _size, crop, rot in self._pages]

    def set_fields(self, fields: list[FormField]):
        self.fields = fields
        self.values = {f.name: f.value for f in fields if f.kind not in ("signature", "button")}
        self._original = dict(self.values)
        self._rebuild_children()

    @property
    def n_pages(self) -> int:
        return len(self._pages)

    def set_page(self, index: int):
        if self.doc is None:
            self._rebuild_children()
            return
        index = max(0, min(index, self.n_pages - 1))
        self.page_index = index
        self._page_size = self._pages[index][0]
        self._texture = None
        self._texture_key = None
        self._rebuild_children()
        self.queue_draw()

    def set_stamp(self, text: str, border: bool, picture: signing.Picture | None = None):
        self.stamp_text = text
        self.border = border
        if picture is not self.picture:
            self.picture = picture
            self._picture_texture = None
            if picture is not None:
                fmt = Gdk.MemoryFormat.R8G8B8A8 if picture.channels == 4 else Gdk.MemoryFormat.R8G8B8
                self._picture_texture = Gdk.MemoryTexture.new(
                    picture.width, picture.height, fmt,
                    GLib.Bytes.new(picture.data), picture.width * picture.channels)
        self.queue_draw()

    def set_tool(self, tool: str):
        self.tool = tool
        self._hover = "none"
        self._set_hover(None)

    def clear_placement(self):
        self.placement = None
        self.queue_draw()
        self.emit("placement-changed")

    # ---- edits ----------------------------------------------------------

    def changed_values(self) -> dict[str, str]:
        return {k: v for k, v in self.values.items() if self._original.get(k) != v}

    def text_items(self) -> list[TextItem]:
        return [t for t in self.texts if t.text.strip()]

    @property
    def has_edits(self) -> bool:
        return bool(self.changed_values() or self.text_items())

    def _set_value(self, name: str, value: str):
        if self.values.get(name) != value:
            self.values[name] = value
            self.emit("edits-changed")

    def empty_signature_fields(self) -> list[FormField]:
        return [f for f in self.fields if f.kind == "signature" and not f.signed and f.widgets]

    # ---- child widgets --------------------------------------------------

    def _display_rect(self, page_index, pdf_rect):
        _size, crop, rot = self._pages[page_index]
        return signing.from_pdf_box(crop, rot, pdf_rect)

    def _rebuild_children(self):
        for c in self._children:
            c.widget.unparent()
        self._children = []
        if self.doc is None:
            self.queue_allocate()
            return

        for f in self.fields:
            if f.readonly or f.kind in ("signature", "button"):
                continue
            for wd in f.widgets:
                if wd.page_index != self.page_index:
                    continue
                rect = self._display_rect(wd.page_index, wd.pdf_rect)
                widget, font_pt = self._make_field_widget(f, wd, rect)
                if widget is None:
                    continue
                widget.set_parent(self)
                self._children.append(_Child(widget, rect, font_pt, f.kind))

        for item in self.texts:
            if item.page_index == self.page_index:
                self._attach_text_item(item)
        self.queue_allocate()
        self.queue_draw()

    def _make_field_widget(self, f: FormField, wd, rect):
        _u, _v, w, h = rect
        auto = 10 if f.multiline else min(12, max(6, (h - 4) * 0.72))
        font_pt = f.font_size or auto
        tip = f.name

        if f.kind == "text" and f.multiline:
            view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False,
                                css_classes=["pdf-field", "pdf-multiline"], tooltip_text=tip)
            view.get_buffer().set_text(self.values.get(f.name, ""))
            view.get_buffer().connect(
                "changed", lambda b: self._set_value(f.name, b.get_text(*b.get_bounds(), False)))
            return view, font_pt

        if f.kind == "text":
            text = Gtk.Text(css_classes=["pdf-field"], tooltip_text=tip,
                            visibility=not (f.flags & (1 << 13)))
            text.set_text(self.values.get(f.name, ""))
            if f.max_len:
                text.set_max_length(f.max_len)
            text.set_alignment({1: 0.5, 2: 1.0}.get(f.quadding, 0.0))
            text.connect("changed", lambda t: self._set_value(f.name, t.get_text()))
            return text, font_pt

        if f.kind in ("checkbox", "radio"):
            on = wd.on_state or "/Yes"
            btn = Gtk.ToggleButton(css_classes=["pdf-check"], tooltip_text=tip,
                                   active=self.values.get(f.name) == on)
            mark = "✔" if f.kind == "checkbox" else "●"
            label = Gtk.Label(label=mark if btn.get_active() else "")
            btn.set_child(label)

            def toggled(b, f=f, on=on, label=label, mark=mark):
                if getattr(b, "_syncing", False):
                    return
                if b.get_active():
                    self._set_value(f.name, on)
                elif self.values.get(f.name) == on:
                    self._set_value(f.name, "/Off")
                label.set_label(mark if b.get_active() else "")
                if f.kind == "radio":
                    self._sync_radio(f)

            btn.connect("toggled", toggled)
            btn._field = f
            btn._on = on
            btn._label = label
            btn._mark = mark
            return btn, min(font_pt, h * 0.8)

        if f.kind in ("combo", "list"):
            current = self.values.get(f.name, "")
            shown = next((d for e, d in f.options if e == current), current)
            btn = Gtk.MenuButton(css_classes=["pdf-field", "pdf-choice"], tooltip_text=tip,
                                 always_show_arrow=False)
            label = Gtk.Label(label=shown, xalign=0, ellipsize=Pango.EllipsizeMode.END)
            btn.set_child(label)
            pop = Gtk.Popover()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            for export, display in f.options:
                item = Gtk.Button(label=display, css_classes=["flat"])
                item.get_child().set_xalign(0)

                def pick(_b, export=export, display=display, label=label, pop=pop, f=f):
                    label.set_label(display)
                    self._set_value(f.name, export)
                    pop.popdown()

                item.connect("clicked", pick)
                box.append(item)
            scroller = Gtk.ScrolledWindow(child=box, propagate_natural_height=True,
                                          max_content_height=320,
                                          hscrollbar_policy=Gtk.PolicyType.NEVER)
            pop.set_child(scroller)
            btn.set_popover(pop)
            btn._label = label
            return btn, font_pt
        return None, font_pt

    def _sync_radio(self, f: FormField):
        value = self.values.get(f.name)
        for c in self._children:
            w = c.widget
            if getattr(w, "_field", None) is f:
                active = value == w._on
                if w.get_active() != active:
                    w._syncing = True
                    w.set_active(active)
                    w._syncing = False
                w._label.set_label(w._mark if active else "")

    # ---- text boxes -----------------------------------------------------

    def _attach_text_item(self, item: TextItem, focus=False):
        box = Gtk.Box(css_classes=["free-text"])
        grip = Gtk.Image(icon_name="list-drag-handle-symbolic", css_classes=["free-text-grip"],
                         tooltip_text="Drag to move")
        grip.set_cursor_from_name("move")
        text = Gtk.Text(css_classes=["free-text-entry"], hexpand=True)
        text.set_text(item.text)
        text.update_property([Gtk.AccessibleProperty.LABEL], ["Text box"])
        remove = Gtk.Button(icon_name="window-close-symbolic", css_classes=["flat", "free-text-remove"],
                            tooltip_text="Remove this text", valign=Gtk.Align.CENTER,
                            focus_on_click=False)
        remove.update_property([Gtk.AccessibleProperty.LABEL], ["Remove text"])
        remove.connect("clicked", lambda _b: self._remove_text_item(item))
        box.append(grip)
        box.append(text)
        box.append(remove)
        box._text = text

        def changed(t):
            item.text = t.get_text()
            self.queue_allocate()
            self.emit("edits-changed")

        text.connect("changed", changed)

        focus_ctl = Gtk.EventControllerFocus()

        def left(_c):
            if not item.text.strip():
                GLib.idle_add(self._remove_text_item, item)

        def entered(_c):
            self.selected_text = item
            self.emit("text-selected", item.size)

        focus_ctl.connect("enter", entered)
        focus_ctl.connect("leave", left)
        text.add_controller(focus_ctl)

        drag = Gtk.GestureDrag()
        start = {}

        def begin(_g, _x, _y):
            start["uv"] = (item.u, item.v)

        def update(_g, dx, dy):
            s, _, _ = self._layout()
            u0, v0 = start["uv"]
            pw, ph = self._page_size
            item.u = min(max(0, u0 + dx / s), pw - 10)
            item.v = min(max(0, v0 + dy / s), ph - 10)
            self.queue_allocate()

        drag.connect("drag-begin", begin)
        drag.connect("drag-update", update)
        drag.connect("drag-end", lambda *_: self.emit("edits-changed"))
        grip.add_controller(drag)

        box.set_parent(self)
        item.widget = box
        self._children.append(_Child(box, item.rect(), item.size, "free-text", item))
        self.queue_allocate()
        if focus:
            GLib.idle_add(text.grab_focus)

    def _remove_text_item(self, item: TextItem):
        if self.selected_text is item:
            self.selected_text = None
        if item in self.texts:
            self.texts.remove(item)
        for c in list(self._children):
            if c.item is item:
                c.widget.unparent()
                self._children.remove(c)
        self.queue_allocate()
        self.emit("edits-changed")
        return GLib.SOURCE_REMOVE

    def resize_selected_text(self, size: float):
        """Apply a new size to the text box being edited, if any."""
        item = self.selected_text
        if item is None or item not in self.texts or item.size == size:
            return
        item.size = size
        self.queue_allocate()
        self.emit("edits-changed")

    def add_text_at(self, u: float, v: float):
        item = TextItem(self.page_index, u, max(0, v - self.text_size * 0.75), self.text_size)
        self.texts.append(item)
        self._attach_text_item(item, focus=True)

    # ---- GTK layout -----------------------------------------------------

    def do_measure(self, orientation, for_size):
        if self.zoom is None or self.doc is None:
            return 0, 0, -1, -1
        pw, ph = self._page_size
        if orientation == Gtk.Orientation.HORIZONTAL:
            size = round(pw * self.zoom + 2 * PAD)
        else:
            size = round(ph * self.zoom + PAD_TOP + PAD_BOTTOM)
        return size, size, -1, -1

    def fit_scale(self) -> float:
        w, h = self.get_width(), self.get_height()
        parent = self.get_parent()
        if parent is not None and self.zoom is not None:
            w, h = parent.get_width(), parent.get_height()
        pw, ph = self._page_size
        return max(0.05, min((w - 2 * PAD) / pw, (h - PAD_TOP - PAD_BOTTOM) / ph))

    def set_zoom(self, zoom: float | None):
        if zoom is not None and zoom <= self.fit_scale() * 1.01:
            zoom = None
        self.zoom = None if zoom is None else min(zoom, 4.0)
        self.queue_resize()
        self.queue_draw()

    @property
    def current_scale(self) -> float:
        return self.zoom or self.fit_scale()

    def do_size_allocate(self, width, height, baseline):
        if self.doc is None:
            return
        s, ox, oy = self._layout()
        for c in self._children:
            if c.item is not None:
                c.rect = c.item.rect()
                c.font_pt = c.item.size
            u, v, w, h = c.rect
            px_font = c.font_pt * s
            self._apply_font(c.widget, px_font)
            if c.kind == "free-text":
                min_w, nat_w, _, _ = c.widget.measure(Gtk.Orientation.HORIZONTAL, -1)
                min_h, nat_h, _, _ = c.widget.measure(Gtk.Orientation.VERTICAL, -1)
                grip_w = remove_w = 16
                rect = Gdk.Rectangle()
                rect.x = round(ox + u * s) - grip_w
                rect.y = round(oy + v * s)
                rect.width = max(min_w, round(w * s) + grip_w + remove_w + 4)
                rect.height = max(min_h, round(h * s))
            else:
                min_w, _, _, _ = c.widget.measure(Gtk.Orientation.HORIZONTAL, -1)
                min_h, _, _, _ = c.widget.measure(Gtk.Orientation.VERTICAL, -1)
                rect = Gdk.Rectangle()
                rect.x = round(ox + u * s)
                rect.y = round(oy + v * s)
                rect.width = max(min_w, round(w * s))
                rect.height = max(min_h, round(h * s))
            c.widget.size_allocate(rect, -1)

    def _apply_font(self, widget, px):
        target = widget
        if isinstance(widget, Gtk.Box):  # free text: the Gtk.Text inside
            target = widget._text
        if getattr(target, "_font_px", None) == round(px, 1):
            return
        target._font_px = round(px, 1)
        attrs = _font_attrs(px)
        if isinstance(target, Gtk.Text):
            target.set_attributes(attrs)
        elif isinstance(target, Gtk.TextView):
            buf = target.get_buffer()
            tag = getattr(target, "_size_tag", None)
            if tag is None:
                tag = buf.create_tag(None)
                target._size_tag = tag
                buf.connect("changed", lambda b: b.apply_tag(tag, *b.get_bounds()))
            dpi = (Gtk.Settings.get_default().get_property("gtk-xft-dpi") or 96 * 1024) / 1024
            tag.set_property("size", max(1, int(px * 72 / dpi * Pango.SCALE)))
            tag.set_property("family", signing.font_family())
            buf.apply_tag(tag, *buf.get_bounds())
        elif hasattr(target, "_label"):
            target._label.set_attributes(attrs)

    # ---- geometry -------------------------------------------------------

    def _layout(self):
        """Return (scale px/pt, origin x, origin y) of the page in the widget."""
        w, h = self.get_width(), self.get_height()
        pw, ph = self._page_size
        scale = self.zoom or max(0.05, min((w - 2 * PAD) / pw, (h - PAD_TOP - PAD_BOTTOM) / ph))
        ox = round(max(PAD, (w - pw * scale) / 2))
        oy = round(PAD_TOP + max(0, (h - PAD_TOP - PAD_BOTTOM - ph * scale) / 2))
        return scale, ox, oy

    def _to_pt(self, x, y):
        s, ox, oy = self._layout()
        return (x - ox) / s, (y - oy) / s

    def _box_px(self):
        if not self.placement or self.placement.page_index != self.page_index:
            return None
        s, ox, oy = self._layout()
        u, v, bw, bh = self.placement.rect
        return ox + u * s, oy + v * s, bw * s, bh * s

    def _sig_field_at(self, pu, pv):
        for f in self.empty_signature_fields():
            for wd in f.widgets:
                if wd.page_index != self.page_index:
                    continue
                u, v, w, h = self._display_rect(wd.page_index, wd.pdf_rect)
                if u <= pu <= u + w and v <= pv <= v + h:
                    return f, (u, v, w, h)
        return None

    def _hit(self, x, y):
        box = self._box_px()
        if not box:
            return None
        bx, by, bw, bh = box
        fixed = self.placement.field_name is not None
        if not fixed and math.hypot(x - (bx + bw), y - (by + bh)) <= HANDLE_R + 4:
            return "resize"
        if bx <= x <= bx + bw and by <= y <= by + bh:
            return "fixed" if fixed else "move"
        return None

    def _clamp(self, rect):
        pw, ph = self._page_size
        u, v, w, h = rect
        w = min(max(w, MIN_BOX[0]), pw)
        h = min(max(h, MIN_BOX[1]), ph)
        u = min(max(u, 0), pw - w)
        v = min(max(v, 0), ph - h)
        return (u, v, w, h)

    # ---- input ----------------------------------------------------------

    def _set_hover(self, what):
        if what != self._hover:
            self._hover = what
            if self.doc is None:
                self.set_cursor_from_name(None)
            elif self.tool == "text":
                self.set_cursor_from_name("text")
            else:
                names = {"move": "move", "resize": "se-resize", "fixed": "default",
                         "field": "pointer", None: "crosshair"}
                self.set_cursor_from_name(names.get(what, "crosshair"))
            self.queue_draw()

    def _on_motion(self, _ctl, x, y):
        if self._drag is None:
            hit = self._hit(x, y)
            if hit is None and self.tool == "sign":
                pu, pv = self._to_pt(x, y)
                if self._sig_field_at(pu, pv):
                    hit = "field"
            self._set_hover(hit)

    def _on_drag_begin(self, gesture, x, y):
        if self.doc is None or self.pick(x, y, Gtk.PickFlags.DEFAULT) is not self:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self.grab_focus()
        pu, pv = self._to_pt(x, y)
        pw, ph = self._page_size
        inside = 0 <= pu <= pw and 0 <= pv <= ph

        if self.tool == "text":
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            if inside and self.allow_text:
                self.add_text_at(pu, pv)
            return

        mode = self._hit(x, y)
        if mode is None:
            if not inside:
                gesture.set_state(Gtk.EventSequenceState.DENIED)
                return
            target = self._sig_field_at(pu, pv)
            if target:
                f, rect = target
                self.placement = signing.Placement(self.page_index, rect, field_name=f.name)
                self.emit("placement-changed")
                self.queue_draw()
                gesture.set_state(Gtk.EventSequenceState.DENIED)
                return
            # Click on empty space: drop a box centred there (keeping its size).
            if self.placement and not self.placement.field_name:
                bw, bh = self.placement.rect[2:]
            else:
                bw, bh = DEFAULT_BOX_PICTURE if self.picture else DEFAULT_BOX
            rect = self._clamp((pu - bw / 2, pv - bh / 2, bw, bh))
            self.placement = signing.Placement(self.page_index, rect)
            mode = "move"
            self.emit("placement-changed")
        if mode == "fixed":
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self._drag = (mode, self.placement.rect)
        self.queue_draw()

    def _on_drag_update(self, _gesture, dx, dy):
        if not self._drag:
            return
        mode, (u, v, w, h) = self._drag
        s, _, _ = self._layout()
        du, dv = dx / s, dy / s
        if mode == "move":
            rect = self._clamp((u + du, v + dv, w, h))
        else:
            pw, ph = self._page_size
            rect = self._clamp((u, v, min(w + du, pw - u), min(h + dv, ph - v)))
        self.placement = signing.Placement(self.page_index, rect)
        self.queue_draw()

    def _on_drag_end(self, *_):
        if self._drag:
            self._drag = None
            self.emit("placement-changed")

    def _on_key(self, _ctl, keyval, _code, state):
        if keyval == Gdk.KEY_Escape and self.tool == "text":
            self.emit("tool-done")
            return True
        box = self.placement if self.placement and self.placement.page_index == self.page_index else None
        if box is None:
            return False
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace):
            self.clear_placement()
            return True
        if box.field_name:
            return False
        step = 10 if state & Gdk.ModifierType.SHIFT_MASK else 1
        moves = {
            Gdk.KEY_Left: (-step, 0), Gdk.KEY_Right: (step, 0),
            Gdk.KEY_Up: (0, -step), Gdk.KEY_Down: (0, step),
        }
        if keyval in moves:
            du, dv = moves[keyval]
            u, v, w, h = box.rect
            self.placement = signing.Placement(self.page_index, self._clamp((u + du, v + dv, w, h)))
            self.queue_draw()
            self.emit("placement-changed")
            return True
        return False

    # ---- rendering ------------------------------------------------------

    def _render_page(self, scale_px: float):
        import pypdfium2.raw as pdfium_c

        page = self.doc[self.page_index]
        try:
            bitmap = page.render(
                scale=scale_px,
                fill_color=(255, 255, 255, 255),
                force_bitmap_format=pdfium_c.FPDFBitmap_BGRA,
                rev_byteorder=False,
                may_draw_forms=True,
            )
            data = GLib.Bytes.new(bytes(bitmap.buffer))
            tex = Gdk.MemoryTexture.new(
                bitmap.width, bitmap.height,
                Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED, data, bitmap.stride,
            )
            bitmap.close()
        finally:
            page.close()
        return tex

    def _ensure_texture(self, scale):
        want = round(min(scale * self.get_scale_factor(), 4.0), 2)
        key = (self.page_index, want)
        if self._texture_key == key:
            return
        if self._texture is None:
            self._texture = self._render_page(want)
            self._texture_key = key
        elif not self._rerender_id:
            # Keep drawing the old (scaled) texture while resizing; re-render
            # once the size settles.
            def rerender():
                self._rerender_id = 0
                if self.doc is not None:
                    s, _, _ = self._layout()
                    w2 = round(min(s * self.get_scale_factor(), 4.0), 2)
                    self._texture = self._render_page(w2)
                    self._texture_key = (self.page_index, w2)
                    self.queue_draw()
                return GLib.SOURCE_REMOVE

            self._rerender_id = GLib.timeout_add(90, rerender)

    def do_snapshot(self, snapshot):
        if self.doc is None:
            return
        s, ox, oy = self._layout()
        pw, ph = self._page_size
        rect = Graphene.Rect().init(ox, oy, pw * s, ph * s)

        shadow = Gsk.RoundedRect()
        shadow.init_from_rect(rect, 2)
        snapshot.append_outset_shadow(shadow, _rgba("rgba(0,0,0,0.18)"), 0, 1, 0, 3)
        snapshot.append_outset_shadow(shadow, _rgba("rgba(0,0,0,0.08)"), 0, 4, 0, 14)

        self._ensure_texture(s)
        snapshot.append_texture(self._texture, rect)

        # Empty signature fields the document asks to be signed.
        if self.tool == "sign":
            cr = None
            for f in self.empty_signature_fields():
                for wd in f.widgets:
                    if wd.page_index != self.page_index:
                        continue
                    if self.placement and self.placement.field_name == f.name:
                        continue
                    u, v, w, h = self._display_rect(wd.page_index, wd.pdf_rect)
                    if cr is None:
                        cr = snapshot.append_cairo(rect)
                    self._draw_sig_field(cr, ox + u * s, oy + v * s, w * s, h * s)

        for c in self._children:
            self.snapshot_child(c.widget, snapshot)

        box = self._box_px()
        if box:
            bx, by, bw, bh = box
            area = Graphene.Rect().init(bx - 12, by - 12, bw + 24, bh + 24)
            cr = snapshot.append_cairo(area)
            self._draw_box(cr, bx, by, bw, bh, s)
            self._draw_picture(snapshot, bx, by, bw, bh, s)
            if not self.placement.field_name:
                self._draw_handle(snapshot.append_cairo(area), bx + bw, by + bh)

    def _draw_sig_field(self, cr, x, y, w, h):
        accent = self._accent()
        cr.save()
        cr.set_source_rgba(*accent, 0.08)
        cr.rectangle(x, y, w, h)
        cr.fill()
        cr.set_line_width(1)
        cr.set_dash([5, 3])
        cr.set_source_rgba(*accent, 0.8)
        cr.rectangle(x + 0.5, y + 0.5, w - 1, h - 1)
        cr.stroke()
        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(Pango.FontDescription.from_string("Sans 9"))
        layout.set_text("Click to sign here", -1)
        _ink, logical = layout.get_pixel_extents()
        if logical.width < w - 8 and logical.height < h - 4:
            cr.move_to(x + (w - logical.width) / 2, y + (h - logical.height) / 2)
            PangoCairo.show_layout(cr, layout)
        cr.restore()

    def _draw_box(self, cr, bx, by, bw, bh, s):
        accent = self._accent()
        ink = signing.STAMP_INK

        cr.set_source_rgba(*accent, 0.12 if self._hover or self._drag else 0.07)
        cr.rectangle(bx, by, bw, bh)
        cr.fill()

        cr.save()
        cr.set_line_width(1)
        cr.set_dash([4, 3])
        cr.set_source_rgba(*accent, 0.9)
        cr.rectangle(bx - 3.5, by - 3.5, bw + 7, bh + 7)
        cr.stroke()
        cr.restore()

        if self.border:
            lw = signing.STAMP_BORDER * s
            cr.set_source_rgb(*ink)
            cr.set_line_width(lw)
            cr.rectangle(bx + lw / 2, by + lw / 2, bw - lw, bh - lw)
            cr.stroke()
        self._draw_text(cr, bx, by, bw, bh, s)

    def _draw_handle(self, cr, hx, hy):
        cr.new_path()
        cr.arc(hx, hy, HANDLE_R, 0, 2 * math.pi)
        cr.set_source_rgb(1, 1, 1)
        cr.fill_preserve()
        cr.set_source_rgb(*self._accent())
        cr.set_line_width(1.5)
        cr.stroke()

    def _layout_picture(self, bw, bh, s):
        has_text = bool(self.stamp_text.strip())
        return signing.picture_layout(bw / s, bh / s, self.picture, has_text)

    def _draw_picture(self, snapshot, bx, by, bw, bh, s):
        rect, _ = self._layout_picture(bw, bh, s)
        if rect is None or self._picture_texture is None:
            return
        x, y, w, h = rect
        bounds = Graphene.Rect().init(bx + x * s, by + y * s, w * s, h * s)
        if hasattr(snapshot, "append_scaled_texture"):  # GTK 4.10+
            snapshot.append_scaled_texture(self._picture_texture, Gsk.ScalingFilter.TRILINEAR, bounds)
        else:
            snapshot.append_texture(self._picture_texture, bounds)

    def _draw_text(self, cr, bx, by, bw, bh, s):
        """Mirror pyHanko's layout: lines at a fixed leading, stretched to fit."""
        lines = self.stamp_text.split("\n")
        if not any(lines):
            return
        fs = signing.STAMP_FONT_SIZE
        leading = round(fs * signing.STAMP_LEADING)
        m = signing.STAMP_MARGIN
        _, left = self._layout_picture(bw, bh, s)  # text goes right of a picture

        layout = PangoCairo.create_layout(cr)
        opts = cairo.FontOptions()
        opts.set_hint_style(cairo.HINT_STYLE_NONE)
        opts.set_hint_metrics(cairo.HINT_METRICS_OFF)
        PangoCairo.context_set_font_options(layout.get_context(), opts)
        PangoCairo.context_set_resolution(layout.get_context(), 72)
        layout.set_font_description(Pango.FontDescription.from_string(f"{self._family} {fs}"))

        widths = []
        for line in lines:
            layout.set_text(line, -1)
            widths.append(layout.get_extents()[1].width / Pango.SCALE)
        nat_w = max(1.0, max(round(w) for w in widths))
        nat_h = leading * len(lines)

        inner_w, inner_h = bw / s - left - m, bh / s - 2 * m
        if inner_w <= 0 or inner_h <= 0:
            return
        k = min(inner_w / nat_w, inner_h / nat_h)
        top = m + (inner_h - nat_h * k) / 2

        cr.save()
        cr.rectangle(bx, by, bw, bh)
        cr.clip()
        cr.translate(bx, by)
        cr.scale(s, s)
        cr.set_source_rgb(*signing.STAMP_INK)
        for i, line in enumerate(lines):
            layout.set_text(line, -1)
            baseline = layout.get_baseline() / Pango.SCALE
            cr.save()
            cr.translate(left, top + (i + 1) * leading * k)
            cr.scale(k, k)
            cr.move_to(0, -baseline)
            PangoCairo.show_layout(cr, layout)
            cr.restore()
        cr.restore()

    def _accent(self):
        # The widget's CSS "color" is @accent_color (see app CSS), which
        # follows the system accent on every libadwaita version.
        c = self.get_color()
        return c.red, c.green, c.blue
