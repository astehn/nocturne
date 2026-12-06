from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import (
    QGraphicsEllipseItem, QGraphicsPixmapItem,
    QGraphicsRectItem, QGraphicsScene, QGraphicsView,
)

from .annotation_pill import AnnotationPill
from .object_list_panel import ObjectListPanel
from .readout_pill import ReadoutPill
from .scroll_input import is_trackpad_scroll, pan_delta
from .theme import BG_0, BG_1
from .zoom_pill import ZoomPill

_ACCENT = QColor("#2dd4bf")
_HANDLES = ("tl", "tr", "bl", "br", "t", "b", "l", "r")


# The divider in SCREEN pixels. Everything about it has to be converted through
# the current zoom, because it lives in scene (image-pixel) coordinates: the old
# divider was a fixed 3 SCENE pixels, which on a 3840x2160 frame fitted to a
# 1000px canvas draws at 0.8 screen pixels — a hairline nobody can grab. That is
# the whole of "#9 before/after divider hard to drag when zoomed out".
# The hand-drawn edge shadow: 24 one-pixel strokes, matching the 24px blur
# radius of the QGraphicsDropShadowEffect this replaces.
_MAX_ZOOM = 32.0   # a single image pixel as a 32px block
_SHADOW_STEPS = 24
_SHADOW_ALPHA = 130   # the effect's own alpha

_DIVIDER_LINE_PX = 2.0      # drawn width
_DIVIDER_GRAB_PX = 14.0     # how close you must be to start a drag
_DIVIDER_KNOB_PX = 26.0     # diameter of the round grab handle


class _DividerKnob(QGraphicsEllipseItem):
    """The round grab handle at the middle of the divider.

    Constant screen size, like the crop handles — a knob that shrank with the
    zoom would reintroduce the very problem it exists to solve.

    Accepts no mouse buttons on purpose: every click passes through to the
    divider itself, which owns the drag. Otherwise the knob would swallow
    presses and the thing that looks most grabbable would be the one part that
    does nothing.
    """

    def __init__(self, parent) -> None:
        r = _DIVIDER_KNOB_PX / 2.0
        super().__init__(-r, -r, _DIVIDER_KNOB_PX, _DIVIDER_KNOB_PX, parent)
        self.setBrush(QBrush(QColor("#0b1220")))
        self.setPen(QPen(_ACCENT, 2))
        self.setZValue(7)
        self.setFlag(self.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def paint(self, painter, option, widget=None) -> None:
        super().paint(painter, option, widget)
        # Two small arrows, so it reads as "drag me sideways" rather than as a
        # dot someone left on the picture.
        painter.setPen(QPen(_ACCENT, 1.6))
        for direction in (-1, 1):
            tip = direction * 6.5
            painter.drawLine(QPointF(tip, 0), QPointF(tip - direction * 3.5, -3.5))
            painter.drawLine(QPointF(tip, 0), QPointF(tip - direction * 3.5, 3.5))


class _Divider(QGraphicsRectItem):
    """Vertical Before/After divider; movable horizontally, reports its x.

    Its drawn width and its grab area are both derived from the current zoom, so
    the line stays visible and the handle stays reachable however far out you
    are. `set_scale` must be called whenever the view zooms.
    """

    def __init__(self, height: float, on_move) -> None:
        super().__init__(-1.0, 0, 2, height)
        self._on_move = on_move
        self._max_x = 1.0
        self._height = height
        self._scale = 1.0
        self.setBrush(QBrush(_ACCENT))
        self.setPen(QPen(Qt.PenStyle.NoPen))
        self.setZValue(6)
        self.setFlag(self.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(self.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setCursor(Qt.CursorShape.SplitHCursor)
        self._knob = _DividerKnob(self)
        self._knob.setPos(0.0, height / 2.0)

    def set_scale(self, scale: float) -> None:
        """Re-size the line and its grab area for a new zoom."""
        self._scale = max(float(scale), 1e-6)
        w = _DIVIDER_LINE_PX / self._scale
        self.prepareGeometryChange()
        self.setRect(-w / 2.0, 0, w, self._height)

    def shape(self):
        """A band wide enough to hit, plus the knob.

        The drawn line is 2 screen pixels; hitting a 2px target with a mouse is
        the complaint this change exists to answer. The grab area is 14, and the
        knob's own circle is included because the knob passes its clicks down
        here rather than handling them.
        """
        half = (_DIVIDER_GRAB_PX / 2.0) / self._scale
        path = QPainterPath()
        # WindingFill, not the default OddEven: the knob's circle overlaps the
        # band, and under odd-even the overlap cancels — leaving a HOLE at the
        # exact centre of the handle, which is where anyone would click.
        path.setFillRule(Qt.FillRule.WindingFill)
        path.addRect(QRectF(-half, 0, half * 2, self._height))
        r = (_DIVIDER_KNOB_PX / 2.0) / self._scale
        path.addEllipse(QPointF(0.0, self._height / 2.0), r, r)
        return path

    def set_max_x(self, max_x: float) -> None:
        self._max_x = max_x

    def itemChange(self, change, value):
        if change == self.GraphicsItemChange.ItemPositionChange:
            x = min(max(0.0, value.x()), self._max_x)
            value.setX(x)
            value.setY(0.0)  # constrain to horizontal movement
            self._on_move(x)
            return value
        return super().itemChange(change, value)


class _Handle(QGraphicsRectItem):
    """Constant-screen-size corner handle that resizes the crop box on drag."""

    def __init__(self, corner: str, overlay) -> None:
        super().__init__(-6, -6, 12, 12)
        self._corner = corner
        self._overlay = overlay
        self.setBrush(QBrush(_ACCENT))
        self.setPen(QPen(QColor("#06201c")))
        self.setZValue(20)
        self.setFlag(self.GraphicsItemFlag.ItemIgnoresTransformations, True)

    def mousePressEvent(self, event) -> None:
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        self._overlay._resize_to(self._corner, event.scenePos())


class _Body(QGraphicsRectItem):
    """Movable crop rectangle; reports geometry changes to the overlay."""

    def __init__(self, overlay) -> None:
        super().__init__()
        self._overlay = overlay
        pen = QPen(_ACCENT, 0, Qt.PenStyle.DashLine)
        self.setPen(pen)
        self.setBrush(QBrush(Qt.BrushStyle.NoBrush))
        self.setZValue(10)
        self.setFlag(self.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(self.GraphicsItemFlag.ItemSendsGeometryChanges, True)

    def itemChange(self, change, value):
        if change == self.GraphicsItemChange.ItemPositionChange:
            value = self._overlay._clamp_body_pos(self, value)
        if change == self.GraphicsItemChange.ItemPositionHasChanged:
            self._overlay._geometry_changed()
        return super().itemChange(change, value)


class ImageView(QGraphicsView):
    cropBoxChanged = Signal(int, int, int, int)
    cropBoxShown = Signal()
    cropDismissRequested = Signal()
    hovered = Signal(int, int, str)     # image x, image y, "main" | "compare"
    hoverLeft = Signal()
    annotationsToggled = Signal(bool)
    # Emitted when the display scale changes materially. The annotation overlay
    # listens: its labels are screen-fixed but its collision avoidance runs in
    # IMAGE coordinates, so the reserved boxes are only correct for one zoom.
    zoomChanged = Signal(float)
    # Every transform or scroll change, unthrottled: linked views
    # (ui/linked_views.py) must follow exactly, and zoomChanged's 2% gate
    # exists for overlay rebuilds, not for this.
    viewChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._item = QGraphicsPixmapItem()
        self._scene.addItem(self._item)
        # NO QGraphicsDropShadowEffect here. A QGraphicsEffect makes Qt
        # rasterise the WHOLE item into an offscreen buffer at device
        # resolution before compositing, so its cost is the zoomed area of the
        # entire image and the viewport does not bound it. Measured on a
        # 5.25 Mpx frame: 409 MB at 0.45x, 2.3 GB at 1.73x, growing as zoom^2 —
        # seven wheel clicks. On 2026-09-06 that took Andreas' 64 GB machine to
        # a 215.9 GB footprint and an unresponsive desktop while he was simply
        # zooming in. The same drawn in drawBackground costs the viewport,
        # once, at any zoom: 389 MB flat out to 236,000x.
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        # Never show scrollbars — zoom/pan (wheel + drag) handles navigation.
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._has_image = False
        # Whether the view is showing the whole image at fit scale. Drives the
        # re-fit in resizeEvent. Initialised HERE, before anything can lay the
        # widget out: Qt delivers a resizeEvent during construction, and reading
        # this attribute before it existed would raise.
        self._fitted = False
        self.horizontalScrollBar().valueChanged.connect(lambda _v: self.viewChanged.emit())
        self.verticalScrollBar().valueChanged.connect(lambda _v: self.viewChanged.emit())
        self._crop_mode = False               # crop stage active (box may still be hidden)
        self._crop_locked = False             # owner is working: box visible, not editable
        self._pixel_cursor = False            # crosshair over image pixels (opt-in)
        self._content_bounds = None           # detected content edges for the next show
        self._guides = "none"                 # composition guides: none | thirds | center
        self._box_modified = False            # user adjusted the box since it was shown
        self._body: _Body | None = None
        self._handles: dict[str, _Handle] = {}
        self._aspect: float | None = None  # width / height
        self._compare_clip = None
        self._compare_item = None
        self._divider = None
        self._split_x = 0.0
        self._annotations = None
        self._signature_item = None      # Export step's signature overlay (opt-in)
        self._annotations_shown = True   # the USER's choice; outlives any one overlay item
        self._zoom_pill = ZoomPill(self.zoom_out, self.fit, self.zoom_in, self)
        self._zoom_pill.raise_()
        self._position_zoom_pill()
        self.readout_pill = ReadoutPill(self)
        self._position_readout_pill()
        self.annotation_pill = AnnotationPill(self._on_annotation_toggled, self)
        self._position_annotation_pill()
        self.object_panel = ObjectListPanel(self)
        self.object_panel.closeRequested.connect(lambda: self.show_object_list(False))
        self._position_object_panel()
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

    def _position_zoom_pill(self) -> None:
        """Bottom-right normally; bottom-LEFT while cropping.

        At bottom-right the pill sits over the crop box's bottom-right handle
        and swallows its drags, which is why crop mode used to hide the pill
        outright — leaving the Trim tool and Upscale Crop with no zoom control
        at all. Moving it keeps both. Bottom-left is free during a crop because
        the readout pill is hidden for the same reason (see set_crop_overlay).
        """
        pill = self._zoom_pill
        pill.adjustSize()
        m = 12
        x = m if self._crop_mode else self.width() - pill.width() - m
        pill.move(x, self.height() - pill.height() - m)

    def _position_readout_pill(self) -> None:
        m = 12
        self.readout_pill.move(m, self.height() - self.readout_pill.height() - m)

    def set_pixel_cursor(self, enabled: bool) -> None:
        """Opt into the crosshair cursor over image pixels. Off by default: the
        crosshair means 'there is a value for this pixel', so only a view with a
        readout wired up should show one."""
        self._pixel_cursor = bool(enabled)

    def _apply_hover_cursor(self, on_image: bool) -> None:
        """Crosshair over image pixels, open hand over the letterbox margin — the
        same predicate driving hovered/hoverLeft signals, so cursor and pill stay
        in step unless the pill hides itself when it has no value for the pixel.
        Left alone entirely in crop mode, where NoDrag's arrow and the crop handles
        own the cursor."""
        if not self._pixel_cursor or self._crop_mode:
            return
        want = (Qt.CursorShape.CrossCursor if on_image
                else Qt.CursorShape.OpenHandCursor)
        if self.viewport().cursor().shape() != want:
            self.viewport().setCursor(want)

    def _position_annotation_pill(self) -> None:
        pill = self.annotation_pill
        pill.adjustSize()
        m = 12
        pill.move(self.width() - pill.width() - m, m)      # top-right, clear of the zoom pill

    def _on_annotation_toggled(self, shown: bool) -> None:
        self._annotations_shown = shown
        if self._annotations is not None:
            self._annotations.setVisible(shown)
        self.annotationsToggled.emit(shown)

    def _position_object_panel(self) -> None:
        """Under the Annotations pill, tall enough to be a real list — the whole
        reason it is here rather than in the right column."""
        m = 12
        pill_bottom = self.annotation_pill.y() + self.annotation_pill.height()
        w = 260
        h = max(160, int(self.height() * 0.55))
        h = min(h, max(160, self.height() - pill_bottom - 2 * m))
        self.object_panel.setFixedSize(w, h)
        self.object_panel.move(self.width() - w - m, pill_bottom + 8)

    def show_object_list(self, shown: bool) -> None:
        self.object_panel.setVisible(bool(shown))
        if shown:
            self._position_object_panel()
            self.object_panel.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # Stay fitted across a resize — but ONLY if the view is still fitted.
        # fit() previously ran solely from set_image(), so any dialog that set its
        # image during __init__ locked in a fit measured against the pre-layout
        # viewport and opened "zoomed out to looks-empty"; star_spikes_dialog
        # carried a hand-rolled showEvent workaround for exactly that.
        #
        # Gated on _fitted so a deliberate zoom survives. Resizing the window
        # while zoomed to 100% must not yank you back out.
        #
        # CLAUDE.md warns that behaviour shared by a widget used in six places
        # should be opt-in. That rule earned itself on the crosshair, which is
        # wrong in a dialog preview. This one is different: "the user has not
        # zoomed, so keep showing the whole image" is correct on every surface,
        # and the surfaces that got it wrong were the ones working around its
        # absence. Safe to reload: scrollbars are ScrollBarAlwaysOff, so
        # fitInView here cannot toggle a scrollbar and re-enter resizeEvent.
        if self._fitted:
            self.fit()
        self._position_zoom_pill()
        self._position_readout_pill()
        self._position_annotation_pill()
        self._position_object_panel()

    # --- before/after compare ---
    def set_compare(self, qimage) -> None:
        self._teardown_compare()
        if qimage is None:
            return
        pm = QPixmap.fromImage(qimage)
        self._compare_clip = QGraphicsRectItem()
        self._compare_clip.setPen(QPen(Qt.PenStyle.NoPen))
        self._compare_clip.setFlag(
            QGraphicsRectItem.GraphicsItemFlag.ItemClipsChildrenToShape, True
        )
        self._compare_clip.setZValue(5)
        self._scene.addItem(self._compare_clip)
        self._compare_item = QGraphicsPixmapItem(pm, self._compare_clip)
        self._split_x = pm.width() / 2.0
        self._divider = _Divider(pm.height(), self._on_divider)
        self._divider.set_max_x(pm.width())
        self._divider.set_scale(self.zoom())
        self._scene.addItem(self._divider)
        self._divider.setPos(self._split_x, 0)
        self._apply_split()

    def compare_active(self) -> bool:
        return self._compare_item is not None

    def _on_divider(self, x: float) -> None:
        self._split_x = x
        self._apply_split()

    def compare_rect(self) -> QRectF:
        """Where the compare image is actually visible, in scene coordinates.

        Empty when there is no compare image. Public because the hover code has
        to ask: deciding before-vs-after from x alone attributes a hover BELOW
        the compare image to it, and samples the wrong picture.
        """
        if self._compare_item is None or self._compare_clip is None:
            return QRectF()
        return self._compare_clip.rect()

    def _apply_split(self) -> None:
        """Clip the compare image to the split AND to the frame on screen.

        The height used to be the compare pixmap's own. A compare image LARGER
        than the current one — crop, advance a step, then toggle before/after —
        was therefore drawn at the scene origin at full size, spilling out into
        the letterbox around the canvas. Those spilled pixels looked like part
        of the picture and were not: hovering them gave no readout at all,
        because they sit outside the scene rect the readout works in.
        """
        if self._compare_item is None:
            return
        pm = self._item.pixmap()
        frame_w = float(pm.width()) if not pm.isNull() else self._compare_item.pixmap().width()
        frame_h = float(pm.height()) if not pm.isNull() else self._compare_item.pixmap().height()
        w = min(max(0.0, self._split_x), frame_w)
        h = min(float(self._compare_item.pixmap().height()), frame_h)
        self._compare_clip.setRect(0, 0, w, h)

    def _teardown_compare(self) -> None:
        for it in (self._divider, self._compare_clip):
            if it is not None:
                self._scene.removeItem(it)
        self._divider = self._compare_clip = self._compare_item = None

    # --- image ---
    def set_image(self, qimage) -> None:
        prev = self._item.pixmap()
        prev_size = (prev.width(), prev.height())
        self._item.setPixmap(QPixmap.fromImage(qimage))
        self._scene.setSceneRect(self._item.boundingRect())
        new_size = (qimage.width(), qimage.height())
        if not self._has_image or new_size != prev_size:
            # fit on first image and whenever the dimensions change (e.g. crop)
            self._has_image = True
            self.fit()

    def _note_zoom(self) -> None:
        """Announce a materially changed display scale.

        The 2% threshold keeps a drag-resize from firing a rebuild per pixel;
        the overlay rebuild is cheap but not free, and nothing visible changes
        below that."""
        self.viewChanged.emit()
        z = self.transform().m11()
        # The readout updates UNTHROTTLED, before the 2% gate below. That gate
        # exists to stop a drag-resize rebuilding overlays per pixel; applied to
        # a number on screen it would leave it reading up to 2% wrong, which at
        # whole-percent precision is visible.
        if self._zoom_pill is not None:
            self._zoom_pill.set_zoom(z)
        prev = getattr(self, "_last_zoom", 0.0)
        if z > 0 and (prev <= 0 or abs(z - prev) / max(prev, 1e-9) > 0.02):
            self._last_zoom = z
            if self._divider is not None:
                self._divider.set_scale(z)   # the line and its grab area are
            self.zoomChanged.emit(z)         # screen-sized, so they track zoom

    def zoom(self) -> float:
        """Current display scale: image pixels -> view pixels."""
        return self.transform().m11()

    def fit(self) -> None:
        if not self._item.pixmap().isNull():
            self.fitInView(self._item, Qt.AspectRatioMode.KeepAspectRatio)
            self._fitted = True
            self._note_zoom()

    def focus_on(self, x: float, y: float, min_scale: float = 1.0) -> None:
        """Centre the view on an image pixel, zooming in if currently zoomed out.

        Used by the plate-solve object list: picking an object should take you to
        it. Zooming only when below `min_scale` means a click never yanks you
        further out than you already were, and never re-zooms if you have
        deliberately zoomed in past it."""
        if self._item.pixmap().isNull():
            return
        current = self.transform().m11()
        if current < min_scale and current > 0:
            self.scale(min_scale / current, min_scale / current)
            self._fitted = False
            self._note_zoom()       # zoomed deliberately; a resize must not undo it
        self.centerOn(float(x), float(y))

    def actual_size(self) -> None:
        self.resetTransform()
        self._fitted = False
        self._note_zoom()

    def drawBackground(self, painter, rect) -> None:
        vp = self.viewport().rect()
        grad = QRadialGradient(vp.center(), max(vp.width(), vp.height()) * 0.7)
        grad.setColorAt(0.0, QColor(BG_1))
        grad.setColorAt(1.0, QColor(BG_0))
        painter.save()
        painter.resetTransform()
        painter.fillRect(vp, QBrush(grad))
        self._draw_edge_shadow(painter, vp)
        painter.restore()

    def _draw_edge_shadow(self, painter, vp) -> None:
        """The soft edge the drop-shadow effect used to give, drawn by hand.

        Concentric strokes of falling alpha around the image rect, in VIEWPORT
        coordinates — so the cost is a handful of rectangle outlines whatever
        the zoom, where the effect it replaces re-rendered the entire image.

        Skipped once the image covers the viewport, which is the only time the
        edge is off-screen anyway, and skipped in crop mode where drawForeground
        already dims everything outside the box.
        """
        if self._item.pixmap().isNull() or self._crop_mode:
            return
        box = self.mapFromScene(self._item.boundingRect()).boundingRect()
        if box.contains(vp):
            return
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for i in range(_SHADOW_STEPS):
            # Squared falloff, so the edge fades the way a blur does rather
            # than as a visible stack of lines.
            alpha = int(_SHADOW_ALPHA * (1.0 - i / _SHADOW_STEPS) ** 2)
            painter.setPen(QPen(QColor(0, 0, 0, alpha), 1))
            painter.drawRect(box.adjusted(-i, -i, i, i))

    def drawForeground(self, painter, rect) -> None:
        """When the crop box is visible: dim the viewport outside the crop rect
        and draw the selected composition guides inside it. Works in device/
        viewport coords, mirroring `drawBackground`'s save/reset/restore."""
        if not (self._crop_mode and self.crop_box_visible()):
            return
        box = self.mapFromScene(self._scene_rect()).boundingRect()
        vp = self.viewport().rect()
        painter.save()
        painter.resetTransform()
        painter.setPen(QPen(Qt.PenStyle.NoPen))
        # Dim the four regions outside the crop rect.
        dim = QColor(0, 0, 0, 120)
        left = box.left()
        right = box.right()
        top = box.top()
        bottom = box.bottom()
        painter.fillRect(QRectF(vp.left(), vp.top(),
                                vp.width(), top - vp.top()), dim)             # above
        painter.fillRect(QRectF(vp.left(), bottom,
                                vp.width(), vp.bottom() - bottom), dim)       # below
        painter.fillRect(QRectF(vp.left(), top,
                                left - vp.left(), bottom - top), dim)         # left
        painter.fillRect(QRectF(right, top,
                                vp.right() - right, bottom - top), dim)       # right
        # Composition guides inside the crop rect.
        if self._guides != "none":
            painter.setPen(QPen(QColor(255, 255, 255, 90), 1))
            w, h = box.width(), box.height()
            if self._guides == "thirds":
                xs = (left + w / 3.0, left + 2.0 * w / 3.0)
                ys = (top + h / 3.0, top + 2.0 * h / 3.0)
            else:  # center
                xs = (left + w / 2.0,)
                ys = (top + h / 2.0,)
            for x in xs:
                painter.drawLine(QPointF(x, top), QPointF(x, bottom))
            for y in ys:
                painter.drawLine(QPointF(left, y), QPointF(right, y))
        painter.restore()

    def zoom_in(self) -> None:
        """Zoom in one step, up to `_MAX_ZOOM`.

        The ceiling is defence in depth rather than the fix for the 2026-09-06
        memory blow-up — that was the drop-shadow effect, removed above. But
        zoom was unbounded, and 1.25 per wheel click reaches 236,000x in sixty:
        far past anything a person can use, and a standing invitation for the
        next overlay that costs something per zoomed pixel. 32x shows a single
        image pixel as a 32px block, which is more than the pixel readout and
        the crosshair need.
        """
        if not self._item.pixmap().isNull() and self.zoom() < _MAX_ZOOM:
            self.scale(1.25, 1.25)
            self._fitted = False
            self._note_zoom()

    def zoom_out(self) -> None:
        if not self._item.pixmap().isNull():
            self.scale(0.8, 0.8)
            self._fitted = False
            self._note_zoom()

    def wheelEvent(self, event) -> None:
        """A trackpad swipe pans; a mouse wheel zooms exactly as it always has.

        The wheel branch reads only the sign, which is why a swipe — a stream
        of dozens of events — used to fire a x1.25 step per event; the swipe
        now goes to a pan instead. The wheel branch itself is the old code,
        unchanged, on purpose: Andreas' mouse sends several events of varying
        size per notch, so scaling by the delta would change how his wheel
        feels. See `scroll_input` for how the two are told apart."""
        if self._item.pixmap().isNull():
            event.accept()
            return
        pos = event.position().toPoint()
        if is_trackpad_scroll(event):
            d = pan_delta(event)
            self._pan_by(d)
            # The picture moved under a still pointer: the readout follows
            # the pixel now under it rather than waiting for a mouse move.
            self._emit_hover_at_scene_pos(self.mapToScene(pos))
        elif event.angleDelta().y() > 0:
            self.zoom_in()
        else:
            self.zoom_out()
        event.accept()

    def viewportEvent(self, event) -> bool:
        # Pinch goes to the widget under the fingers — usually the viewport,
        # which the scroll area does not forward to any handler of ours...
        if event.type() == QEvent.Type.NativeGesture:
            return self._native_gesture(event)
        return super().viewportEvent(event)

    def event(self, event) -> bool:
        # ...but over a pill (children of the VIEW) it lands here instead. A
        # handled gesture is accepted, so one over the viewport does not also
        # travel up to this and zoom twice.
        if event.type() == QEvent.Type.NativeGesture:
            return self._native_gesture(event)
        return super().event(event)

    def _native_gesture(self, event) -> bool:
        kind = event.gestureType()
        if self._item.pixmap().isNull():
            event.accept()
            return True
        # From the GLOBAL position. Delivered through the window, position()
        # is in window coordinates, not the viewport's; anchoring on it crept
        # the picture toward the toolbar with every pinch.
        pos = self.viewport().mapFromGlobal(event.globalPosition()).toPoint()
        if kind == Qt.NativeGestureType.ZoomNativeGesture:
            self._zoom_about(1.0 + event.value(), pos)
            self._emit_hover_at_scene_pos(self.mapToScene(pos))
            event.accept()
            return True
        if kind == Qt.NativeGestureType.SmartZoomNativeGesture:
            # The two-finger double tap: Preview's toggle between the whole
            # picture and its real pixels, at the spot tapped.
            if self._fitted:
                scene = self.mapToScene(pos)
                self.actual_size()
                self.centerOn(scene)
            else:
                self.fit()
            event.accept()
            return True
        return False

    def _fit_zoom(self) -> float:
        vw, vh = self.viewport().width(), self.viewport().height()
        pm = self._item.pixmap()
        if pm.isNull() or pm.width() <= 0 or pm.height() <= 0:
            return 1.0
        return min(vw / pm.width(), vh / pm.height())

    def _zoom_about(self, factor: float, view_pos) -> None:
        """Scale by `factor` keeping the image point under `view_pos` still.

        Explicit rather than AnchorUnderMouse, which uses the last MOUSE MOVE
        position and only while Qt believes the pointer is over the widget —
        neither is a pinch's own position. Clamped between half the fit scale
        (further out is only empty background) and `_MAX_ZOOM` — in the
        direction of travel only: the wheel can leave the zoom outside that
        range, and a pinch out must never snap IN to the floor."""
        if self._item.pixmap().isNull() or factor <= 0:
            return
        z = self.zoom()
        if z <= 0:
            return
        if factor > 1.0:
            target = min(_MAX_ZOOM, z * factor)
        else:
            target = max(self._fit_zoom() * 0.5, z * factor)
        if (target - z) * (factor - 1.0) <= 1e-12:
            return
        anchor = self.mapToScene(view_pos)
        old = self.transformationAnchor()
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.scale(target / z, target / z)
        self.setTransformationAnchor(old)
        drift = self.mapFromScene(anchor) - view_pos
        self._pan_by(QPointF(-drift.x(), -drift.y()))
        self._fitted = False
        self._note_zoom()

    def _pan_by(self, delta: QPointF) -> None:
        """Move the picture by `delta` screen pixels, as a hand-drag would.
        The scroll bars are hidden but still hold the scroll position."""
        h, v = self.horizontalScrollBar(), self.verticalScrollBar()
        h.setValue(h.value() - round(delta.x()))
        v.setValue(v.value() - round(delta.y()))

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        self._emit_hover_at_scene_pos(self.mapToScene(event.position().toPoint()),
                                      panning=bool(event.buttons()))

    def mouseReleaseEvent(self, event) -> None:
        """Qt's ScrollHandDrag release handler resets the viewport to the open
        hand; re-apply ours or the user sits on an open hand over the image until
        they nudge the mouse."""
        super().mouseReleaseEvent(event)
        pos = self.mapToScene(event.position().toPoint())
        self._apply_hover_cursor(self._image_pixel_at(pos) is not None)

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.hoverLeft.emit()

    def _image_pixel_at(self, scene_pos) -> tuple[int, int] | None:
        """The image pixel under `scene_pos`, or None if there isn't one — crop
        mode, no image, or outside the frame. Scene coordinates ARE image pixel
        coordinates: the scene rect is the pixmap item's bounding rect with the
        item at the origin.

        floor(), not int(): int() truncates toward zero, which would map scene
        coordinates in (-1, 0) to pixel 0 instead of off-image."""
        if self._crop_mode or self._item.pixmap().isNull():
            return None
        x, y = math.floor(scene_pos.x()), math.floor(scene_pos.y())
        pm = self._item.pixmap()
        if not (0 <= x < pm.width() and 0 <= y < pm.height()):
            return None
        return x, y

    def _emit_hover_at_scene_pos(self, scene_pos, panning: bool = False) -> None:
        """Report the pixel under the cursor, naming which side of the
        before/after divider it is on so the caller samples the image the user is
        actually looking at, and match the cursor to it. While a button is held
        the cursor is left alone so Qt's closed 'grabbing' hand survives the pan."""
        pixel = self._image_pixel_at(scene_pos)
        if not panning:
            self._apply_hover_cursor(pixel is not None)
        if pixel is None:
            self.hoverLeft.emit()
            return
        # Both axes, and the compare image's real bounds — not just x < split.
        # A hover below a compare image shorter than the frame was still called
        # "compare", so the caller sampled a picture that is not under the
        # cursor and reported its pixel values as if it were.
        side = "compare" if self.compare_rect().contains(scene_pos) else "main"
        self.hovered.emit(pixel[0], pixel[1], side)

    # --- crop overlay ---
    def set_crop_overlay(self, enabled: bool, content_bounds=None,
                         aspect_ratio=None) -> None:
        """Toggle crop *mode* and store the detected content bounds. Crop mode
        being on is distinct from the box being visible — this never draws the
        box; the first click (or `show_crop_box`) does."""
        self._crop_mode = enabled
        self._aspect = aspect_ratio
        self._content_bounds = content_bounds
        # Keep the zoom pill, but move it off the bottom-right crop handle,
        # which it would otherwise cover and steal drags from. Hiding it was the
        # old answer and it cost Trim and Upscale Crop their zoom control.
        self._position_zoom_pill()
        if enabled:
            self.readout_pill.hide()
        if not enabled:
            self._teardown_overlay()
            self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            return
        self.setDragMode(QGraphicsView.DragMode.NoDrag)  # let the box take drags

    def show_crop_box(self) -> None:
        """Build + show the crop body/handles at the stored content bounds
        (idempotent) and announce it via `cropBoxShown`."""
        if self._body is not None:
            return  # already visible
        self._body = _Body(self)
        self._scene.addItem(self._body)
        for name in _HANDLES:
            h = _Handle(name, self)
            self._handles[name] = h
            self._scene.addItem(h)
        bounds = self._content_bounds
        if bounds is None:
            pm = self._item.pixmap()
            bounds = (0, pm.height(), 0, pm.width())
        self._set_bounds(bounds)
        self._box_modified = False  # fresh box at content edges — nothing to lose yet
        self.viewport().update()
        self.cropBoxShown.emit()

    def hide_crop_box(self) -> None:
        """Remove the crop body/handles but stay in crop mode."""
        self._teardown_overlay()
        self.viewport().update()

    def set_crop_locked(self, locked: bool) -> None:
        """The crop box's share of a busy gate (busy_gate.py sweeps widgets;
        the box is scene items). Locked, it stays on screen but cannot be
        dragged, resized, shown or dismissed: every one of those starts with a
        press, which is swallowed. Zoom (the wheel, the pill) is untouched."""
        self._crop_locked = bool(locked)

    def crop_box_visible(self) -> bool:
        return self._body is not None

    def crop_box_modified(self) -> bool:
        """True if the user has moved/resized/reshaped the box since it appeared."""
        return self._box_modified

    def set_guides(self, kind: str) -> None:
        """Select composition guides: "none" | "thirds" | "center"."""
        self._guides = kind
        self.viewport().update()

    def mousePressEvent(self, event) -> None:
        pos = event.position().toPoint()
        if self._crop_mode and self._crop_locked:
            event.accept()
            return
        # First click while in crop mode reveals the box at the detected edges.
        if self._crop_mode and not self.crop_box_visible():
            scene_pos = self.mapToScene(pos)
            if self._item.sceneBoundingRect().contains(scene_pos):
                self.show_crop_box()
            super().mousePressEvent(event)
            return
        # A click on the dimmed area (not the box or a handle) asks to dismiss.
        if self._crop_mode and self.crop_box_visible():
            item = self.itemAt(pos)
            if item is None or item is self._item:
                self.cropDismissRequested.emit()
                event.accept()
                return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if (event.key() == Qt.Key.Key_Escape and not self._crop_locked
                and self._crop_mode and self.crop_box_visible()):
            self.cropDismissRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def set_aspect(self, aspect_ratio) -> None:
        self._aspect = aspect_ratio

    def apply_aspect(self, aspect_ratio, *, untouched: bool = False) -> None:
        """Lock to a ratio and immediately reshape the current box to it (centered).

        `untouched` leaves the box counted as not adjusted by the user — for a
        caller giving a just-shown box the shape already chosen, which is no
        work to lose if it is dismissed.

        Reshaped at CONSTANT AREA, then clamped to the image, so changing your
        mind about the ratio does not change how much you had selected.

        It used to keep the width and derive the height, which silently did
        nothing whenever the result was too tall to fit: measured 2026-08-31 on a
        300x200 frame, "1:1" and "4:5" both left the box at 300x200. Every
        Seestar frame is 3840x2160, so on real images those two ratios had never
        moved the box at all — in Crop or in Share.

        Fitting the ratio inside the current box instead fixes that but shrinks
        it every time: on the same frame, 1:1 then 16:9 then 4:5 walked a
        full-frame box down to 90x112. Constant area is stable — switching back
        and forth returns to the size you had.
        """
        self._aspect = aspect_ratio
        if self._body is None or aspect_ratio is None:
            return
        pm = self._item.pixmap()
        iw, ih = float(pm.width()), float(pm.height())
        r = self._scene_rect()
        cw = max(1.0, min(r.width(), iw))
        ch = max(1.0, min(r.height(), ih))
        area = cw * ch
        w = math.sqrt(area * aspect_ratio)
        h = w / aspect_ratio
        if w > iw:                       # too wide for the frame
            w, h = iw, iw / aspect_ratio
        if h > ih:                       # too tall for the frame
            w, h = ih * aspect_ratio, ih
        # Keep the centre where it was, but never let the box leave the image —
        # crop_bounds clamps to the pixmap, so a box hanging over the edge would
        # report a different ratio than it draws.
        cx = min(max(r.center().x(), w / 2), iw - w / 2)
        cy = min(max(r.center().y(), h / 2), ih - h / 2)
        self._body.setPos(0, 0)
        self._body.setRect(QRectF(cx - w / 2, cy - h / 2, w, h))
        self._position_handles()
        modified = self._box_modified
        self._emit_bounds()
        if untouched:
            self._box_modified = modified

    def _teardown_overlay(self) -> None:
        if self._body is not None:
            self._scene.removeItem(self._body)
            self._body = None
        for h in self._handles.values():
            self._scene.removeItem(h)
        self._handles.clear()

    # --- signature overlay (Export step only) ---
    def set_signature_overlay(self, layer) -> None:
        """Show the signature layer over the picture, exactly where the export
        will put it: image coordinates, above the image, below annotations.
        None removes it. OPT-IN like set_pixel_cursor — this widget sits in six
        surfaces, and nothing is added unless a caller asks."""
        if self._signature_item is not None:
            self._scene.removeItem(self._signature_item)
            self._signature_item = None
        if layer is None:
            return
        import numpy as np
        rgba = np.ascontiguousarray(
            np.clip(layer.rgba * 255.0 + 0.5, 0, 255).astype(np.uint8))
        h, w = rgba.shape[:2]
        qi = QImage(rgba.data, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
        item = QGraphicsPixmapItem(QPixmap.fromImage(qi))
        item.setPos(layer.x, layer.y)
        item.setZValue(4)
        item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._scene.addItem(item)
        self._signature_item = item

    # --- annotation overlay (DSO labels + compass + scale bar) ---
    def set_annotations(self, group, *, keep_visibility: bool = False) -> None:
        """Annotations are CLIPPED to the image. A big nebula's true-size circle
        legitimately runs past the frame edge, but without a clip it also paints
        across the empty canvas around the image, which reads as a broken
        overlay rather than an object larger than the field.

        `keep_visibility` is for callers that merely REBUILD the overlay — a zoom
        relayout, a layer or density change. They replace the item, and hidden-ness
        used to ride on the item, so every zoom switched the overlay back on
        (reported 2026-08-14). Callers that put a solve on screen at the user's
        request leave it False: pressing Solve must show the result."""
        if self._annotations is not None:
            self._scene.removeItem(self._annotations)
            self._annotations = None
        if group is None:
            self.annotation_pill.hide()
            self._annotations_shown = True   # a cleared overlay starts shown next time
            return
        if not keep_visibility:
            self._annotations_shown = True
        self.annotation_pill.set_shown(self._annotations_shown)
        self.annotation_pill.show()
        self.annotation_pill.raise_()
        pm = self._item.pixmap()
        clip = QGraphicsRectItem(0, 0, pm.width(), pm.height())
        clip.setPen(QPen(Qt.PenStyle.NoPen))
        clip.setFlag(QGraphicsRectItem.GraphicsItemFlag.ItemClipsChildrenToShape, True)
        clip.setZValue(8)
        group.setParentItem(clip)
        clip.setVisible(self._annotations_shown)
        self._scene.addItem(clip)
        self._annotations = clip

    def _set_bounds(self, bounds) -> None:
        top, bottom, left, right = bounds
        self._body.setPos(0, 0)
        self._body.setRect(QRectF(left, top, max(1, right - left), max(1, bottom - top)))
        self._position_handles()

    def _scene_rect(self) -> QRectF:
        return self._body.mapRectToScene(self._body.rect())

    def _position_handles(self) -> None:
        r = self._scene_rect()
        cx, cy = r.center().x(), r.center().y()
        pts = {
            "tl": (r.left(), r.top()), "tr": (r.right(), r.top()),
            "bl": (r.left(), r.bottom()), "br": (r.right(), r.bottom()),
            "t": (cx, r.top()), "b": (cx, r.bottom()),
            "l": (r.left(), cy), "r": (r.right(), cy),
        }
        for name, h in self._handles.items():
            x, y = pts[name]
            h.setPos(x, y)

    def _image_wh(self) -> tuple[float, float]:
        pm = self._item.pixmap()
        return float(pm.width()), float(pm.height())

    def _clamp_body_pos(self, body, pos: QPointF) -> QPointF:
        """Constrain a proposed body position so the box's scene rect stays inside
        the image — slides the box back in, preserving its size. A box larger than
        the image (shouldn't happen) pins to the top-left."""
        W, H = self._image_wh()
        r = body.rect()                       # item-local rect: carries left/top + size
        lo_x, hi_x = -r.left(), W - r.right()   # keep [left+x, right+x] within [0, W]
        lo_y, hi_y = -r.top(), H - r.bottom()
        if hi_x < lo_x:
            hi_x = lo_x
        if hi_y < lo_y:
            hi_y = lo_y
        return QPointF(min(max(pos.x(), lo_x), hi_x), min(max(pos.y(), lo_y), hi_y))

    def _resize_to(self, name: str, scene_pos) -> None:
        W, H = self._image_wh()
        r = self._scene_rect()
        x0, y0, x1, y1 = r.left(), r.top(), r.right(), r.bottom()
        px = min(max(scene_pos.x(), 0.0), W)          # clamp the drag point to the image
        py = min(max(scene_pos.y(), 0.0), H)
        if "l" in name:
            x0 = px
        if "r" in name:
            x1 = px
        if "t" in name:
            y0 = py
        if "b" in name:
            y1 = py
        x0, x1 = sorted((x0, x1))
        y0, y1 = sorted((y0, y1))
        if self._aspect:
            # Grow the aspect-locked box from the un-dragged anchor edge toward the
            # drag, capped so it stays inside the image (preserves ratio + bounds).
            anchor_x = x1 if "l" in name else x0
            anchor_y = y1 if "t" in name else y0
            avail_w = anchor_x if "l" in name else (W - anchor_x)
            avail_h = anchor_y if "t" in name else (H - anchor_y)
            drive_h = (y1 - y0) if name in ("t", "b") else (x1 - x0) / self._aspect
            h = max(1.0, min(drive_h, avail_h, avail_w / self._aspect))
            w = h * self._aspect
            x0, x1 = (anchor_x - w, anchor_x) if "l" in name else (anchor_x, anchor_x + w)
            y0, y1 = (anchor_y - h, anchor_y) if "t" in name else (anchor_y, anchor_y + h)
        self._body.setPos(0, 0)
        self._body.setRect(QRectF(x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0)))
        self._position_handles()
        self._geometry_changed()

    def _geometry_changed(self) -> None:
        self._position_handles()
        self._emit_bounds()

    def image_size(self) -> tuple[int, int]:
        """(width, height) of the image on the canvas, in the pixels
        crop_bounds() is measured in — without touching the image data."""
        pm = self._item.pixmap()
        return pm.width(), pm.height()

    def crop_bounds(self) -> tuple[int, int, int, int]:
        r = self._scene_rect()
        pm = self._item.pixmap()
        top = max(0, min(int(round(r.top())), pm.height()))
        bottom = max(0, min(int(round(r.bottom())), pm.height()))
        left = max(0, min(int(round(r.left())), pm.width()))
        right = max(0, min(int(round(r.right())), pm.width()))
        return top, bottom, left, right

    def _emit_bounds(self) -> None:
        self._box_modified = True  # any user-driven bounds change counts as work
        self.cropBoxChanged.emit(*self.crop_bounds())
