from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import replace

import numpy as np
import shiboken6

from PySide6.QtCore import QThreadPool, QTimer, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog,
    QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QSizePolicy, QSlider, QSplitter, QVBoxLayout, QWidget,
)

from ..core.crop import PICTURE, shape_ratio
from ..core.plate import PlateText, plate_text
from ..core.signature import capture_details
from ..core.presets import PRESETS, style_from_dict, style_to_dict
from ..core.share_video import TIMELINE, end_card, render_frames, video_size
from ..core.tasks import CancelToken, Cancelled
from ..core.video_encode import encode_mp4
from ..core.share import (
    CAPTION_SIZES, DEFAULT_CAPTION_SIZE, DEFAULT_SIZE, FORMATS, SIZES,
    centered_crop, share_filename,
)
from .share_render import (
    compose_share, qimage_from_rgb8, save_share, share_output_size, to_clipboard,
)
from ..settings import start_dir
from .fonts import PLATE_FAMILIES, available_families
from .shape_picker import ShapePicker

# Typing pause before the preview recomposes. 90 ms is what main_window uses for
# its tint/de-green/levels previews; curves uses 60 for a drag, which is a
# faster gesture than typing.
_TEXT_DEBOUNCE_MS = 90

# Longest edge the PREVIEW is composed at. The pane is about 600 px and the view
# scales whatever it is given down to fit, so composing 33 Mpx for it (133 after
# an Upscale Crop) is pure waste — at "Full size" that was an image the size of
# the master per typing pause. Export and Copy are unaffected: this is a preview
# economy, not a size limit.
PREVIEW_CAP = 1600

# How often the Save video status reads the encoder's frame count. Five times a
# second is smooth for a job of tens of seconds and costs nothing.
_VIDEO_POLL_MS = 200
_NOTHING_CHANGED = "Nothing has changed since this image was opened"
from .busy_gate import BusyGate, keep_live
from .image_view import ImageView
from .plate_render import ANCHORS, TREATMENTS, plate_overflows
from .preview_runner import PreviewRunner
from .progress_ring import ProgressRing
from .theme import TEXT_DIM
from .worker import run_async
from . import file_dialogs
from .help_link import HelpLink


def _set_box(box: QComboBox, value) -> None:
    """Move a combo to `value` WITHOUT emitting its signal — a value the code
    chose must not be recorded as a value the user chose."""
    index = box.findData(value)
    if index >= 0:
        box.blockSignals(True)
        box.setCurrentIndex(index)
        box.blockSignals(False)


# Wide enough for "Humanist — Manrope" and "Bottom centre" without eliding,
# narrow enough to leave the picture the rest of a 1000 px dialog.
_SIDE_W = 290


def _dim(text: str) -> QLabel:
    """A quiet form label. Every control in the side column gets one — the row
    layout had none, so a box reading "Medium" sat under one reading "2048 px"
    with nothing to say which size was which."""
    lb = QLabel(text)
    lb.setStyleSheet("color: #8b8f96;")
    return lb


class ShareDialog(QDialog):
    def __init__(self, rgb8: np.ndarray, metadata: dict, settings, parent=None,
                 annotated_rgb8: np.ndarray | None = None,
                 annotations_on: bool = True, settings_saver=None,
                 *, is_async=None,
                 before_provider: Callable[..., np.ndarray] | None = None,
                 video_ready: bool = True, signature_dir: str | None = None,
                 open_settings: Callable[..., None] | None = None) -> None:
        """`annotated_rgb8` is the same frame with the plate-solve overlay burned
        in, supplied only when a valid solution exists. Sharing an annotated
        image was previously impossible — Share received raw pixels, so the one
        way to publish labels was a PNG export, which skips the reframing and
        caption this dialog exists for.

        `is_async()` False composes, exports and copies inline — the tests'
        setting, and MainWindow's when its own `_async_enabled` is off.

        `before_provider(box, token)` returns the before image cropped to `box`
        (t, b, l, r) in `rgb8`'s coordinates, cropping before it stretches so a
        133 MP mosaic never holds a full-frame stretched copy. It is called on
        the worker, because replaying the opened image costs real time; without
        one there is no video to offer. `video_ready` False leaves the button
        visible but off: with nothing done since opening, the wipe would run
        from the finished picture to itself."""
        super().__init__(parent)
        self.setWindowTitle("Share")
        self.setMinimumSize(800, 500)
        self.resize(1000, 640)
        self._rgb8 = rgb8
        self._annotated_rgb8 = annotated_rgb8
        self._annotations_on = bool(annotated_rgb8 is not None and annotations_on)
        self._metadata = metadata
        self._settings = settings
        self._settings_saver = settings_saver
        self._aspect: float | None = None
        self._aspect_label = "Original"
        self._caption_on = True
        self._size = DEFAULT_SIZE
        self._ext = "jpg"
        self._save_runner = save_share            # injectable for tests
        self._clipboard_runner = to_clipboard    # injectable for tests
        self._before_provider = before_provider
        self._video_token: CancelToken | None = None
        self._video_running = False
        self._video_progress = [0, TIMELINE.frame_count]
        # Built first: _compose_current() writes the "will not fit" warning here,
        # and the first compose happens while the rest of the dialog is still
        # being assembled.
        self.status = QLabel("")
        self.status.setWordWrap(True)
        # Composing runs on the pool: the preview (latest wins, as every live
        # preview) and Export/Copy (the window dimmed, Close live). Measured on
        # the 33 MP M 8 drizzle, 2026-10-06: a Full-size export held the window
        # 0.31 s, opening it 0.33 s.
        self._is_async = is_async if is_async is not None else (lambda: False)
        self._pool = QThreadPool.globalInstance()
        self._runner = PreviewRunner(self, pool=self._pool, is_async=self._is_async)
        self._preview_seq = 0
        self._gate = BusyGate()
        self._working = False
        self._closed = False
        self.status_ring = ProgressRing(size="small")
        self.status_ring.hide()
        self._runner.busyChanged.connect(lambda _b: self._sync_ring())

        # Type size stays in share_caption_size: it is the same quantity that
        # field always held — caption size as a fraction of the composited
        # height — and the plate has no size slot of its own to put it in.
        self._cap_size = getattr(settings, "share_caption_size", DEFAULT_CAPTION_SIZE)
        # Has the USER chosen a look this session? Until they do, annotations get
        # to pick the safe treatment for them; afterwards their choice stands.
        self._placement_touched = False

        self._presets = self._preset_catalogue()
        start = self._starting_style()
        self._cap_colour = start.colour

        self._image_view = ImageView()
        self._image_view.setMinimumSize(360, 320)
        self._image_view.set_image(qimage_from_rgb8(self._source()))
        self._image_view.set_crop_overlay(True, aspect_ratio=None)
        self._image_view.cropBoxChanged.connect(lambda *_: self._refresh_preview())
        self._image_view.cropBoxShown.connect(self._refresh_preview)

        # An ImageView, not a QLabel holding a scaled pixmap. Andreas asked for
        # pan/tilt/zoom here (2026-09-13) so he can judge the title plate's
        # placement, colour and size — at pane scale a 4096 px share renders
        # around 25%, which is not a size anyone can decide typography at.
        #
        # The left pane already uses this widget, and it brings fit-on-new-image,
        # fit-across-resize-unless-deliberately-zoomed, and the zoom pill with
        # it. That deleted the bespoke `_paint_preview` scaling plus the
        # resizeEvent and showEvent workarounds that existed to re-fit a pixmap
        # by hand. Crop overlay is left OFF: the reframing box belongs to the
        # left pane, and a second one here would be the third crop tool on
        # screen.
        self._preview_view = ImageView()
        self._preview_view.setMinimumSize(240, 220)
        self._preview_view.setSizePolicy(QSizePolicy.Policy.Ignored,
                                         QSizePolicy.Policy.Ignored)
        self._preview_image = None

        self._reframe_hint = QLabel(
            "Slide or resize the frame to choose what is included. "
            "Your image is not changed — only this shared copy.")
        self._reframe_hint.setStyleSheet("color: #8b8f96;")
        self._reframe_hint.setWordWrap(True)
        self._reframe_hint.setVisible(False)


        # Shape buttons shared with Crop, Trim and Upscale (shape_picker.py).
        # No Free: this fits the whole picture to a shape, and its Original is
        # the picture as it is — no frame at all.
        self.shape_picker = ShapePicker(offer_free=False, title="Post as", make_label=_dim)
        self.shape_picker.set_picture_ratio(rgb8.shape[1] / rgb8.shape[0])
        self.shape_picker.shapeChanged.connect(self._select_shape)
        # Output controls. Every one of these used to be a constant in the
        # source: 2048 px, JPEG, quality 92. For a tool that exists to produce a
        # file for somewhere else, not being able to say how big or what format
        # was the clearest sense in which it was unfinished.
        self._size_box = QComboBox()
        for label, px in SIZES:
            self._size_box.addItem(label, px)
        self._size_box.setCurrentIndex([px for _, px in SIZES].index(DEFAULT_SIZE))
        self._size_box.currentIndexChanged.connect(self._set_size)
        self._size_box.setToolTip("Longest edge of the shared image (never upscaled)")

        self._format_box = QComboBox()
        for label, ext in FORMATS:
            self._format_box.addItem(label, ext)
        self._format_box.currentIndexChanged.connect(self._set_format)
        self._format_box.setToolTip("PNG is lossless — better for labels and the title plate")

        # Share's own switch, off every time the dialog opens (he signs some
        # pictures, not all); the PNG, size and opacity are the same Settings ▸
        # Signature that Export uses. A place picked here is this share's only.
        from .signature_controls import SignatureControls
        saver = settings_saver
        self._open_settings_cb = open_settings
        self._signature = SignatureControls(
            settings, (lambda: saver(settings)) if saver else (lambda: None),
            store_dir=signature_dir,
            open_settings=self._open_signature_settings if open_settings else None)
        self._signature.set_on(False)
        self._signature.changed.connect(self._refresh_preview)

        self._caption_check = QCheckBox("Title plate")
        self._caption_check.setChecked(True)
        self._caption_check.toggled.connect(self._set_caption)
        # Only offered when a solution exists — a dead checkbox would imply the
        # feature is broken rather than unavailable.
        self._annot_check = QCheckBox("Annotations")
        self._annot_check.setChecked(self._annotations_on)
        self._annot_check.setVisible(annotated_rgb8 is not None)
        self._annot_check.toggled.connect(self._set_annotations)
        out_form = QFormLayout()
        out_form.setContentsMargins(0, 0, 0, 0)
        out_form.setSpacing(6)
        out_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        out_form.addRow(_dim("Image size"), self._size_box)
        out_form.addRow(_dim("Format"), self._format_box)

        # "Post as", not "Crop". This is the third place in the app with a green
        # handled box on an image, and Andreas read it as a third crop tool
        # (2026-09-02). It is not one: the box only exists once a ratio is
        # chosen and apply_aspect locks it to that ratio, so there is no
        # free-form rectangle here — you slide a fixed shape over a finished
        # picture, and the picture is not changed. Crop composes the image and
        # Trim finishes it; this fits the result into somebody else's frame,
        # once per destination.
        frame_col = QVBoxLayout()
        frame_col.setContentsMargins(0, 0, 0, 0)
        frame_col.addWidget(self.shape_picker)
        frame_col.addSpacing(8)
        frame_col.addLayout(out_form)
        frame_col.addWidget(self._annot_check)
        aspect_wrap = QWidget()
        aspect_wrap.setLayout(frame_col)

        # Three fields rather than one line, because the plate is a composition
        # and not a strip: the object gets one weight, its common name another,
        # the exposure details a third. Each is free text and each is clearable —
        # the auto-fill is a starting point, never a constraint. Reset restores
        # what the image itself says.
        text = plate_text(self._metadata, self._settings.handle)
        self._designation_edit = QLineEdit(text.designation)
        self._designation_edit.setPlaceholderText("Object")
        self._common_edit = QLineEdit(text.common)
        self._common_edit.setPlaceholderText("Common name")
        self._credit_edit = QLineEdit(text.credit)
        self._credit_edit.setPlaceholderText("Exposure, date, @handle")
        # DEBOUNCED, like every other live preview in the app. Composing per
        # keystroke means one whole share image per character, and at "Full
        # size" that is the cropped resolution — an image the size of the
        # master, allocated and thrown away on every key. This dialog's own
        # resizeEvent already refuses to do that ("composing a 4096 px share on
        # each one would make the dialog crawl") and the text fields did it
        # anyway. Share was the only such dialog with no debounce at all.
        self._text_timer = QTimer(self)
        self._text_timer.setSingleShot(True)
        self._text_timer.setInterval(_TEXT_DEBOUNCE_MS)
        self._text_timer.timeout.connect(self._refresh_preview)
        for edit in (self._designation_edit, self._common_edit, self._credit_edit):
            edit.textChanged.connect(lambda _t: self._text_timer.start())
            # Show the START of the line. A QLineEdit leaves the cursor at the
            # end, so in the side column the credit opened reading
            # "25m · 1233 × 10s · @andreas" — the tail of its own text, which
            # looks like the beginning has been lost.
            edit.setCursorPosition(0)
        # The end card's wordmark. Part of the video only — the still never
        # carries it, so it is not wired to the preview.
        self._wordmark_edit = QLineEdit(str(getattr(settings, "share_wordmark", "NOCTURNE")))
        self._wordmark_edit.setPlaceholderText("Leave empty for none")
        self._wordmark_edit.setToolTip("The last line of the video's end card")
        self._wordmark_edit.setCursorPosition(0)
        reset_btn = QPushButton("↺")
        reset_btn.setObjectName("glyph")   # the theme's 14 px side padding hid the ↺
        reset_btn.setFixedWidth(30)
        reset_btn.setToolTip("Restore the three lines this image's data gives")
        reset_btn.clicked.connect(self._reset_slots)

        self._preset_box = QComboBox()
        for name in self._presets:
            self._preset_box.addItem(name, name)
        _set_box(self._preset_box, start.name)
        self._preset_box.currentIndexChanged.connect(self._set_preset)
        self._preset_box.setToolTip("A whole look in one click — type, treatment and placement")

        # available_families() drops any face Qt refused, so the menu can never
        # offer type the painter would silently substitute. It used to fall back
        # to the full list when NOTHING registered — which put all five names in
        # the menu and drew every one of them in the system font, with nothing
        # said. That is the precise failure bundling exists to prevent: the
        # export is wrong and the app looks fine. An empty menu is honest.
        self._family_box = QComboBox()
        _families = available_families()
        for label, family in _families:
            self._family_box.addItem(label, family)
        if not _families:
            self._family_box.addItem("System font — bundled type unavailable", "")
            self._family_box.setEnabled(False)
        _set_box(self._family_box, start.family)
        self._family_box.currentIndexChanged.connect(self._set_family)
        self._family_box.setToolTip("Bundled with Nocturne, so the export looks the "
                                    "same on every machine")

        self._cap_size_box = QComboBox()
        for label, frac in CAPTION_SIZES:
            self._cap_size_box.addItem(label, frac)
        fracs = [f for _, f in CAPTION_SIZES]
        self._cap_size_box.setCurrentIndex(
            min(range(len(fracs)), key=lambda i: abs(fracs[i] - self._cap_size)))
        self._cap_size_box.currentIndexChanged.connect(self._set_cap_size)
        self._cap_size_box.setToolTip(
            "Relative to the image, so it stays right at every export size")

        self._colour_btn = QPushButton()
        self._colour_btn.setFixedWidth(34)
        self._colour_btn.setToolTip("Text colour")
        self._colour_btn.clicked.connect(self._pick_colour)
        self._paint_colour_btn()

        # 30% floor: the thin subtitle and credit weights disappear into a busy
        # star field below it, and a plate nobody can read is not a choice.
        # Always opens at 100% and is never saved (Andreas, 2026-10-10): a
        # faded plate is a choice for one picture, and inheriting it unseen on
        # the next share is a surprise, not a house style.
        self._opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self._opacity_slider.setRange(30, 100)
        self._opacity_slider.setSingleStep(5)
        self._opacity_slider.setPageStep(10)
        self._opacity_slider.setValue(100)
        self._opacity_slider.setToolTip(
            "How strongly the text shows. Lower lets the picture through the "
            "letters, so the plate sits in the image rather than on top of it")
        self._opacity_val = QLabel(f"{self._opacity_slider.value()}%")
        self._opacity_val.setMinimumWidth(36)
        self._opacity_slider.valueChanged.connect(self._set_opacity)

        self._treatment_box = QComboBox()
        for label, key in TREATMENTS:
            self._treatment_box.addItem(label, key)
        _set_box(self._treatment_box, start.treatment)
        self._treatment_box.currentIndexChanged.connect(self._set_treatment)
        self._treatment_box.setToolTip("What sits behind the text so it stays readable")

        self._anchor_box = QComboBox()
        for label, key in ANCHORS:
            self._anchor_box.addItem(label, key)
        _set_box(self._anchor_box, start.anchor)
        self._anchor_box.currentIndexChanged.connect(self._set_anchor)
        self._anchor_box.setToolTip("Where the plate sits on the picture")

        self._apply_annotation_treatment_default()

        # ONE LABELLED COLUMN, not three horizontal rows.
        #
        # The rows fought the shape of the window: the dialog is wide, the
        # pictures are usually tall, and three rows of chrome came off the top
        # of the pane where you judge the type. Worse, nothing was labelled — a
        # box reading "Medium" sat two rows under one reading "2048 px" with
        # nothing to say that one is the type size and the other the image's.
        # Down the side there is room for a name beside every control.
        text_row = QHBoxLayout()
        text_row.setContentsMargins(0, 0, 0, 0)
        text_row.addWidget(self._credit_edit, 1)
        text_row.addWidget(reset_btn)          # inline, not floating on its own line

        plate_form = QFormLayout()
        plate_form.setContentsMargins(0, 0, 0, 0)
        plate_form.setSpacing(6)
        plate_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        plate_form.addRow(_dim("Object"), self._designation_edit)
        plate_form.addRow(_dim("Name"), self._common_edit)
        plate_form.addRow(_dim("Credit"), text_row)

        style_form = QFormLayout()
        style_form.setContentsMargins(0, 0, 0, 0)
        style_form.setSpacing(6)
        style_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        style_form.addRow(_dim("Look"), self._preset_box)
        style_form.addRow(_dim("Typeface"), self._family_box)
        style_form.addRow(_dim("Type size"), self._cap_size_box)
        style_form.addRow(_dim("Colour"), self._colour_btn)
        opacity_row = QHBoxLayout()
        opacity_row.setContentsMargins(0, 0, 0, 0)
        opacity_row.addWidget(self._opacity_slider, 1)
        opacity_row.addWidget(self._opacity_val)
        style_form.addRow(_dim("Opacity"), opacity_row)
        style_form.addRow(_dim("Background"), self._treatment_box)
        style_form.addRow(_dim("Position"), self._anchor_box)

        caption_row = QVBoxLayout()
        caption_row.setContentsMargins(0, 0, 0, 0)
        caption_row.addLayout(plate_form)
        caption_row.addSpacing(10)
        caption_row.addLayout(style_form)
        self._caption_wrap = QWidget()
        self._caption_wrap.setLayout(caption_row)
        self._caption_wrap.setEnabled(self._caption_on)

        # The preview is NOT colour-managed and the export is, so the exported
        # file is slightly less saturated than what is on screen — measured
        # 2026-09-05 on a Pacman share: identical pixels, but the file is tagged
        # sRGB and the preview is untagged, so a wide-gamut display paints the
        # preview with its own wider primaries. About 13% more apparent
        # saturation, concentrated in the warm tones; neutral sky is unaffected.
        #
        # Said here rather than fixed, deliberately. Fixing it properly needs
        # the display's ICC profile, which Qt does not expose (no
        # QScreen.colorSpace, no QWindow.setColorSpace in 6.11), so it would
        # take ColorSync through ctypes — macOS-only, and Andreas' reason for
        # declining it is portability: Nocturne would need a per-platform
        # equivalent before it could move off macOS. Assuming Display P3 was
        # rejected as trading a known error for an invisible one on an external
        # sRGB monitor.
        self._colour_note = QLabel(
            "The exported file is colour-managed; this preview is not, so the "
            "file will look very slightly less saturated. The file is the "
            "accurate one.")
        self._colour_note.setWordWrap(True)
        self._colour_note.setStyleSheet(f"color: {TEXT_DIM}; font-size: 11px;")

        self._export_btn = QPushButton("Export…")
        self._export_btn.clicked.connect(self._on_export_clicked)
        self._copy_btn = QPushButton("Copy to clipboard")
        self._copy_btn.clicked.connect(self._do_copy)
        self._video_btn = QPushButton("Save video…")
        self._video_ready = video_ready
        self._video_btn.setToolTip("A before/after wipe of this framing, as an MP4"
                                   if video_ready else _NOTHING_CHANGED)
        self._video_btn.setEnabled(video_ready)
        self._video_btn.clicked.connect(self._on_video_clicked)
        self._video_btn.setVisible(before_provider is not None)
        self._video_hint = QLabel("9:16 fills a phone screen")
        self._video_hint.setStyleSheet(f"color: {TEXT_DIM}; font-size: 11px;")
        self._video_timer = QTimer(self)
        self._video_timer.setInterval(_VIDEO_POLL_MS)
        self._video_timer.timeout.connect(self._tick_video_progress)
        buttons = QHBoxLayout()
        buttons.addWidget(self._export_btn)
        buttons.addWidget(self._copy_btn)
        buttons.addWidget(self._video_btn)
        buttons.addStretch(1)
        self._close_btn = keep_live(QPushButton("Close"))
        self._close_btn.clicked.connect(self.reject)
        buttons.addWidget(self._close_btn)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self._image_view)
        self.splitter.addWidget(self._preview_view)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([500, 500])
        self.splitter.setChildrenCollapsible(False)
        # The left pane is the REFRAMING control, not a "before" view: it holds
        # the crop box you drag to choose what gets framed. On "Original" the
        # box is hidden and _current_crop falls through to the full frame, so
        # the pane does nothing at all — and takes half the width from the pane
        # where you are actually judging the result. Shown only when it earns
        # the space. Andreas, 2026-09-02: "more valuable to have the preview as
        # big as possible rather than show a before and after view."
        self._sync_crop_pane()

        def _rule():
            f = QFrame()
            f.setFrameShape(QFrame.Shape.HLine)
            f.setStyleSheet("color: #33373d;")
            return f

        side = QVBoxLayout()
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(10)
        side.addWidget(aspect_wrap)
        side.addWidget(_rule())
        side.addWidget(self._caption_check)
        side.addWidget(self._caption_wrap)
        side.addWidget(_rule())
        side.addWidget(self._signature)
        # Outside the plate's wrap: the end card draws the wordmark whether or
        # not the title plate is on, so the field must stay editable when it
        # is off. Hidden without a video to feed — a dead field reads as broken.
        video_form = QFormLayout()
        video_form.setContentsMargins(0, 0, 0, 0)
        video_form.setSpacing(6)
        video_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        video_form.addRow(_dim("Wordmark"), self._wordmark_edit)
        self._video_wrap = QWidget()
        self._video_wrap.setLayout(video_form)
        self._video_wrap.setVisible(before_provider is not None)
        side.addWidget(self._video_wrap)
        side.addStretch(1)
        self._side = QWidget()
        self._side.setLayout(side)
        self._side.setFixedWidth(_SIDE_W)
        # Scrolls: the shape buttons (2026-10-10) are taller than the text row
        # they replaced, and at the dialog's opening 640 px the plate rows were
        # being squeezed into each other rather than pushed down.
        side_scroll = QScrollArea()
        side_scroll.setWidget(self._side)
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(QFrame.Shape.NoFrame)
        side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_scroll.setFixedWidth(_SIDE_W + side_scroll.verticalScrollBar().sizeHint().width())
        self._side_scroll = side_scroll

        picture = QVBoxLayout()
        picture.setContentsMargins(0, 0, 0, 0)
        picture.setSpacing(6)
        picture.addWidget(self._reframe_hint)
        picture.addWidget(self.splitter, 1)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.addWidget(self._side_scroll)
        body.addLayout(picture, 1)

        root = QVBoxLayout(self)
        root.addLayout(body, 1)
        root.addWidget(self._colour_note)
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.addWidget(self.status_ring, 0, Qt.AlignmentFlag.AlignVCenter)
        status_row.addWidget(self.status, 1)
        root.addLayout(status_row)
        self.help_link = HelpLink("share", self)
        root.addWidget(self.help_link, 0, Qt.AlignmentFlag.AlignRight)
        root.addLayout(buttons)
        root.addWidget(self._video_hint)
        self._sync_video_hint()

        self._refresh_preview()

    # --- the look ---
    def _preset_catalogue(self) -> dict:
        """The shipped presets first, then the user's own saved looks.

        A malformed saved look is skipped rather than raised on: a settings file
        must never be able to stop Share from opening."""
        catalogue = {p.name: p for p in PRESETS}
        for data in list(getattr(self._settings, "plate_user_presets", None) or []):
            try:
                style = style_from_dict(dict(data))
            except (AttributeError, TypeError, ValueError):
                continue
            catalogue[style.name] = style
        return catalogue

    def _starting_style(self):
        """Last session's look, or the saved preset, or the default.

        `plate_style` is only trusted when it names the preset that is actually
        selected — otherwise the two disagree and one of them silently loses."""
        name = str(getattr(self._settings, "plate_preset", "") or "")
        if name not in self._presets:
            name = PRESETS[0].name
        saved = dict(getattr(self._settings, "plate_style", None) or {})
        if saved.get("name") == name:
            try:
                return style_from_dict(saved)
            except (TypeError, ValueError):
                pass
        return self._presets[name]

    def _base_preset(self):
        return self._presets.get(self._preset_box.currentData(), PRESETS[0])

    def _style(self):
        """The style the preview and the export both use. One place, so the two
        cannot disagree — the same reason _compose_current() is the only compose
        path.

        Sizes are scaled rather than set: the preset decides the relationship
        between the three lines, and the size control decides how loud the whole
        plate is. Setting one of them absolutely would flatten the hierarchy the
        preset exists to express.
        """
        base = self._base_preset()
        scale = float(self._cap_size) / DEFAULT_CAPTION_SIZE
        return replace(base,
                       family=self._family_box.currentData() or base.family,
                       treatment=self._treatment_box.currentData() or base.treatment,
                       anchor=self._anchor_box.currentData() or base.anchor,
                       colour=self._cap_colour,
                       text_opacity=self._opacity_slider.value() / 100.0,
                       size_title=base.size_title * scale,
                       size_sub=base.size_sub * scale,
                       size_credit=base.size_credit * scale)

    def _plate(self) -> PlateText:
        if not self._caption_on:
            return PlateText("", "", "")
        return PlateText(self._designation_edit.text().strip(),
                         self._common_edit.text().strip(),
                         self._credit_edit.text().strip())

    def _sync_style_boxes(self, style) -> None:
        """Point every control at `style` without any of them reporting a user
        choice — a preset is one decision, not five. Opacity is left where
        the user put it: it is not part of a look."""
        _set_box(self._family_box, style.family)
        _set_box(self._treatment_box, style.treatment)
        _set_box(self._anchor_box, style.anchor)
        self._cap_colour = style.colour
        self._paint_colour_btn()

    def _set_opacity(self, value: int) -> None:
        self._opacity_val.setText(f"{value}%")      # nothing to save: see __init__
        self._refresh_preview()

    def _set_preset(self, _i: int) -> None:
        self._placement_touched = True     # a preset IS a chosen look
        self._sync_style_boxes(self._base_preset())
        self._persist_plate_style()
        self._refresh_preview()

    def _set_family(self, _i: int) -> None:
        self._persist_plate_style()
        self._refresh_preview()

    def _set_treatment(self, _i: int) -> None:
        self._placement_touched = True
        self._persist_plate_style()
        self._refresh_preview()

    def _set_anchor(self, _i: int) -> None:
        self._persist_plate_style()
        self._refresh_preview()

    # --- aspect / plate text ---
    def _source(self) -> np.ndarray:
        """The pixels every downstream step works from — clean or annotated."""
        if self._annotations_on and self._annotated_rgb8 is not None:
            return self._annotated_rgb8
        return self._rgb8

    def _set_annotations(self, on) -> None:
        self._annotations_on = bool(on)
        self._apply_annotation_treatment_default()
        # Re-set the canvas so the crop box keeps its geometry while the pixels
        # underneath it change.
        box = self._image_view.crop_box() if hasattr(self._image_view, "crop_box") else None
        self._image_view.set_image(qimage_from_rgb8(self._source()))
        if box is not None and hasattr(self._image_view, "show_crop_box"):
            self._image_view.show_crop_box()
        self._refresh_preview()

    def _select_shape(self, name: str) -> None:
        """`name` is a stored shape name ("Picture", "1:1", "9:16"); the
        picker is set to it first, so calling this in code keeps it honest."""
        if name != self.shape_picker.shape():
            self.shape_picker.set_shape(name)
        aspect = None if name == PICTURE else shape_ratio(name)
        self._aspect = aspect
        self._aspect_label = self.shape_picker.label()
        self._image_view.set_aspect(aspect)
        if aspect is None:
            # Original = full frame, no crop. Drop any prior aspect box so the
            # user can go "back" to the whole image (crop_box hidden -> _current_crop
            # falls through to the full-frame centered_crop).
            self._image_view.hide_crop_box()
        else:
            self._image_view.show_crop_box()
            self._image_view.apply_aspect(aspect)
        self._sync_crop_pane()
        self._sync_video_hint()
        self._refresh_preview()

    def _sync_video_hint(self) -> None:
        if hasattr(self, "_video_hint"):        # _select_shape can run mid-build
            self._video_hint.setVisible(self._before_provider is not None
                                        and self.shape_picker.shape() != "9:16")

    def _sync_crop_pane(self) -> None:
        """Show the reframing pane only while it can do something.

        It holds the crop box; on "Original" that box is hidden and the crop
        falls through to the full frame, so the pane is a static copy of the
        picture taking half the width from the preview.
        """
        reframing = self._aspect is not None
        self._image_view.setVisible(reframing)
        # Said only while the box is up, and said where the box is. The
        # reassurance that matters is not "here is a crop tool" but "this one
        # does not change your picture" — the other two do.
        self._reframe_hint.setVisible(reframing)
        self._paint_preview()

    def _set_size(self, _index: int) -> None:
        self._size = self._size_box.currentData()
        self._refresh_preview()

    def _set_format(self, _index: int) -> None:
        self._ext = self._format_box.currentData()

    def _set_caption(self, on) -> None:
        self._caption_on = bool(on)
        self._caption_wrap.setEnabled(self._caption_on)
        self._refresh_preview()

    def _reset_slots(self) -> None:
        text = plate_text(self._metadata, self._settings.handle)
        for edit, value in ((self._designation_edit, text.designation),
                            (self._common_edit, text.common),
                            (self._credit_edit, text.credit)):
            edit.blockSignals(True)
            edit.setText(value)
            edit.setCursorPosition(0)      # show the start, not the tail
            edit.blockSignals(False)
        self._refresh_preview()            # one redraw, not three

    def _paint_colour_btn(self) -> None:
        self._colour_btn.setStyleSheet(
            f"background:{self._cap_colour}; border:1px solid #666;")

    def _pick_colour(self) -> None:
        c = QColorDialog.getColor(QColor(self._cap_colour), self, "Plate colour")
        if c.isValid():
            self._cap_colour = c.name()
            self._paint_colour_btn()
            self._persist_plate_style()
            self._refresh_preview()

    def _apply_annotation_treatment_default(self) -> None:
        """With annotations burned in, put the plate on a MATTE by default.

        Every other treatment paints over the bottom of the picture — and with an
        overlay present, that is whatever the overlay drew there. On a real
        NGC 7000 export the old caption band swallowed the RA grid labels and cut
        the B 358 object label in half. The two features were built independently
        and neither knew about the other; the matte extends the canvas instead,
        so a collision is not possible rather than merely unlikely.

        A DEFAULT, not a lock: the dropdown still offers every treatment, and
        once the user picks a look themselves that choice is respected for the
        rest of the session. The combo is moved too, so it never reads
        "Gradient" while the preview shows a matte. Deliberately not persisted —
        it belongs to "this share has annotations", not to the user's house
        style.
        """
        if self._placement_touched:
            return
        _set_box(self._treatment_box,
                 "matte" if self._annotations_on else self._base_preset().treatment)

    def _set_cap_size(self, _i: int) -> None:
        self._cap_size = self._cap_size_box.currentData()
        self._persist_plate_style()
        self._refresh_preview()

    def _persist_plate_style(self) -> None:
        """Style is a personal house style, not a per-image choice — re-picking
        it on every share would be absurd. The TEXT is deliberately not saved:
        it belongs to this image; nor is the opacity, which starts at full on
        every open."""
        style = replace(self._style(), text_opacity=1.0)
        if not self._placement_touched and self._annotations_on:
            # The matte came from this image carrying annotations, not from the
            # user. Saving it would make one annotated share change every share
            # that followed.
            style = replace(style, treatment=self._base_preset().treatment)
        self._settings.plate_preset = style.name
        self._settings.plate_style = style_to_dict(style)
        self._settings.share_caption_size = self._cap_size
        if self._settings_saver:
            self._settings_saver(self._settings)

    # --- crop / compose ---
    def _current_crop(self):
        h, w = self._source().shape[:2]
        if self._image_view.crop_box_visible():
            top, bottom, left, right = self._image_view.crop_bounds()
            if bottom - top > 0 and right - left > 0:
                return (top, bottom, left, right)
        return centered_crop(w, h, self._aspect)

    def _export_pixel_size(self) -> tuple[int, int]:
        """The size of the FILE the current settings would write."""
        return share_output_size(self._current_crop(), self._size)

    def _full_pixel_size(self) -> tuple[int, int]:
        """The size with no cap at all — what "Full size" means."""
        return share_output_size(self._current_crop(), None)

    def _preview_edge(self) -> int | None:
        """Longest edge to compose the PREVIEW at: the chosen size, capped."""
        return min(self._size, PREVIEW_CAP) if self._size else PREVIEW_CAP

    def _snapshot(self, *, for_preview: bool = False) -> tuple:
        """Everything `_compose` reads, read now, on the UI thread."""
        spec = self._signature.spec()
        sig = (spec, capture_details(self._metadata)) if spec is not None else None
        return (self._source(), self._current_crop(), self._plate(),
                self._preview_edge() if for_preview else self._size, self._style(), sig)

    @staticmethod
    def _compose(snap) -> QImage:
        """THE compose — preview, export and clipboard all come through here,
        on whichever thread. `snap` is everything it reads, taken on the UI
        thread, so a control moved while it runs changes nothing about the
        image it makes. Static: a pool job must not hold the dialog."""
        source, crop, plate, edge, style, sig = snap
        return compose_share(source, crop, plate, longest_edge=edge, style=style,
                             signature=sig)

    @staticmethod
    def _compose_and_save(snap, path: str, save) -> tuple[int, int]:
        image = ShareDialog._compose(snap)
        save(image, path)
        return image.width(), image.height()

    def _compose_current(self, *, for_preview: bool = False) -> QImage:
        image = self._compose(self._snapshot(for_preview=for_preview))
        self._note_wrap()
        return image

    def _note_wrap(self) -> None:
        plate = self._plate()
        # The flag means "this wrapped", not "this was lost" — it is set on ANY
        # second line, and a two-line nebula name fits perfectly well. Saying
        # "will not fit" claimed text had been dropped when nothing had, and
        # contradicted the help, which already words it as wrapping.
        #
        # MEASURED at export dimensions, never read off the compose that just
        # happened. The wrap verdict is NOT scale-invariant: across all five
        # plate families and seven text lengths, 9 of 35 cases disagreed between
        # a full-size compose and a capped one, at exactly the borderline
        # lengths where the warning is worth having. The warning describes the
        # FILE, so it has to be measured against the file's size.
        drawn = bool(plate.designation or plate.common or plate.credit)
        self._wrapped = bool(drawn and plate_overflows(
            plate, self._style(), *self._export_pixel_size()))
        self._show_status()

    def _show_status(self, message: str = "") -> None:
        """One label, two channels: a transient result and a standing warning.

        Export and Copy both wrote straight to `self.status`, so the wrap notice
        vanished the moment you acted on it — the user reads "this wrapped",
        exports, and the reason it wrapped disappears. The warning outlives the
        message that shares its line.
        """
        if not message and getattr(self, "_working", False):
            message = self._work_message    # "Saving…" stays until the job lands
        warning = ("Long text has wrapped to a second line — shorten it or "
                   "choose a smaller size if you would rather it did not."
                   if getattr(self, "_wrapped", False) else "")
        self.status.setText(" · ".join(x for x in (message, warning) if x))

    def _open_signature_settings(self) -> None:
        """Settings ▸ Signature over this dialog; the owner updates the shared
        settings object in place, so re-reading it is enough."""
        self._open_settings_cb(self)
        self._signature.reload()
        self._refresh_preview()

    def _sync_signature_place(self) -> None:
        """Keep the signature clear of the title plate by FOOTPRINT: every place
        whose box would touch the plate's real rectangle (a band is the full
        width, a long credit reaches across) is taken out of play. Measured at
        the FILE's size, so preview and file agree on the place."""
        from ..core.signature import (MARGIN_FRAC, PLACES, SignatureSpec,
                                      signature_box, spec_from_settings)
        from ..signature_store import load_signature
        from .plate_render import plate_footprint
        from .signature_render import DETAILS_HEIGHT_FRAC
        taken: list[str] = []
        s = self._settings
        png = load_signature(s.signature_path) if s.signature_path else None
        if png is not None:
            w, h = self._export_pixel_size()
            foot = plate_footprint(self._plate(), self._style(), w, h)
            if foot is not None:
                gap = round(MARGIN_FRAC * min(w, h))
                fx0, fy0, fx1, fy1 = foot
                spec = spec_from_settings(s)
                has_text = bool(spec.details and capture_details(self._metadata))
                for place in PLACES:
                    x, y, bw, bh = signature_box(
                        w, h, SignatureSpec(spec.path, place, spec.size, spec.opacity,
                                            spec.details and has_text),
                        png.size[0] / max(png.size[1], 1), DETAILS_HEIGHT_FRAC)
                    if (x < fx1 + gap and x + bw > fx0 - gap
                            and y < fy1 + gap and y + bh > fy0 - gap):
                        taken.append(place)
        self._signature.disable_places(taken)

    def _refresh_preview(self) -> None:
        self._sync_signature_place()
        if not self._is_async():
            self._preview_image = self._compose_current(for_preview=True)
            self._paint_preview()
            return
        snap = self._snapshot(for_preview=True)
        self._note_wrap()               # a measurement, not a compose: it stays here
        # A counter, not the snapshot: the key is compared, and the snapshot
        # holds arrays. Every request is new, and only the newest is painted.
        self._preview_seq += 1
        compose = ShareDialog._compose
        self._runner.request(self._preview_seq, lambda: compose(snap), self._show_preview)

    def _show_preview(self, image: QImage) -> None:
        self._preview_image = image
        self._paint_preview()

    def _paint_preview(self) -> None:
        """Hand the composed image to the view.

        Still a separate method from `_refresh_preview` so a resize can repaint
        without recomposing — a drag emits a resize per frame and composing a
        4096 px share on each one would make the dialog crawl. The view does the
        fitting itself, including the first-open case that used to need a
        showEvent workaround here.
        """
        if getattr(self, "_preview_image", None) is None:
            return
        self._preview_view.set_image(self._preview_image)

    def resizeEvent(self, event) -> None:
        # Re-scale from the stored image rather than recomposing: a drag emits a
        # resize per frame, and composing a 4096 px share on each one would make
        # the dialog crawl.
        super().resizeEvent(event)
        self._paint_preview()

    # --- export / copy ---
    def _on_export_clicked(self) -> None:
        default_name = share_filename(self._metadata.get("source_label"),
                                       self._aspect_label, self._ext)
        default_path = os.path.join(start_dir(self._settings.base_dir), default_name)
        flt = "PNG (*.png)" if self._ext == "png" else "JPEG (*.jpg)"
        path, _ = file_dialogs.save_file(self, "Export share image", default_path, flt)
        if path:
            self._do_export(path)

    def _do_export(self, path: str) -> None:
        if self._working:
            return
        name = os.path.basename(path)
        if not self._is_async():
            image = self._compose_current()
            self._save_runner(image, path)
            self._saved(name, (image.width(), image.height()))
            return
        snap, save = self._snapshot(), self._save_runner
        self._note_wrap()
        work = ShareDialog._compose_and_save
        self._work(f"Saving {name}…", lambda: work(snap, path, save),
                   lambda size: self._saved(name, size),
                   lambda exc: self._show_status(f"Could not save {name}: {exc}"))

    def _saved(self, name: str, size) -> None:
        # Report the pixel size: it is the thing you check before posting, and
        # "Saved name.jpg" alone never answered it.
        self._show_status(f"Saved {name} — {size[0]} × {size[1]}")

    def _do_copy(self) -> None:
        if self._working:
            return
        if not self._is_async():
            self._clipboard_runner(self._compose_current())
            self._show_status("Copied to clipboard.")
            return
        snap = self._snapshot()
        self._note_wrap()

        def landed(image) -> None:
            # The clipboard is GUI-only: composed on the pool, set here.
            self._clipboard_runner(image)
            self._show_status("Copied to clipboard.")

        compose = ShareDialog._compose
        self._work("Copying…", lambda: compose(snap), landed,
                   lambda exc: self._show_status(f"Could not copy: {exc}"))

    def _work(self, message: str, job, landed, failed) -> None:
        """Run `job` on the pool with the window dimmed (Close live) and the
        ring turning; `landed`/`failed` back here, unless the window closed."""
        self._working = True
        self._work_message = message
        # The video button is the video job's Cancel, so only that job leaves it live.
        extra = () if self._video_running else (self._video_btn,)
        self._gate.close(self._side, self._export_btn, self._copy_btn, *extra)
        self._image_view.set_crop_locked(True)
        self._show_status(message)
        self._sync_ring()

        def finish() -> bool:
            if self._closed or not shiboken6.isValid(self):
                return False
            self._working = False
            self._gate.open()
            self._image_view.set_crop_locked(False)
            self._sync_ring()
            return True

        run_async(self._pool, job,
                  lambda result: finish() and landed(result),
                  lambda exc: finish() and failed(exc))

    # --- video ---
    def _on_video_clicked(self) -> None:
        if self._video_running:
            if self._video_token is not None:
                self._video_token.cancel()
            return
        default_name = share_filename(self._metadata.get("source_label"),
                                      self._aspect_label, "mp4")
        default_path = os.path.join(start_dir(self._settings.base_dir), default_name)
        path, _ = file_dialogs.save_file(self, "Save share video", default_path,
                                         "MP4 video (*.mp4)")
        if path:
            self._do_save_video(path)

    def _persist_wordmark(self, *, always: bool = False) -> None:
        text = self._wordmark_edit.text()
        if not always and text == getattr(self._settings, "share_wordmark", None):
            return
        self._settings.share_wordmark = text
        if self._settings_saver:
            self._settings_saver(self._settings)

    @staticmethod
    def _render_video(after_full, crop, card, provider, path, token, progress):
        """The whole job, on the worker. Static for the same reason as _compose:
        a pool job must not hold the dialog. Writes only `progress[0]`, an int
        the UI timer reads — never a widget."""
        t, b, l, r = crop
        # Replaying the before can take seconds before the encoder's first
        # check, so a Cancel pressed meanwhile is honoured here.
        token.check()
        before = np.ascontiguousarray(provider(crop, token))
        after = np.ascontiguousarray(after_full[t:b, l:r])
        token.check()
        size = video_size(r - l, b - t)

        def tick(done: int, _total: int) -> None:
            progress[0] = done

        encode_mp4(render_frames(before, after, card, size), path, size,
                   total=TIMELINE.frame_count, token=token, on_progress=tick)
        return size

    def _do_save_video(self, path: str) -> None:
        if self._working or self._before_provider is None or not self._video_ready:
            return
        name = os.path.basename(path)
        crop = self._current_crop()
        t, b, l, r = crop
        if b - t <= 0 or r - l <= 0:
            self._show_status("Nothing to render — the frame is empty.")
            return
        self._persist_wordmark(always=True)
        plate = self._plate()
        title = " · ".join(x for x in (plate.designation, plate.common) if x)
        card = end_card(title, plate.credit, self._wordmark_edit.text())
        source, provider = self._source(), self._before_provider
        token = self._video_token = CancelToken()
        progress = self._video_progress = [0, TIMELINE.frame_count]
        render = ShareDialog._render_video

        def job():
            return render(source, crop, card, provider, path, token, progress)

        if not self._is_async():
            try:
                size = job()
            except Cancelled:
                self._show_status("Video cancelled.")
                return
            except Exception as exc:  # noqa: BLE001 - reported, as Export does
                self._show_status(f"Could not save {name}: {exc}")
                return
            self._video_saved(name, size)
            return

        def landed(size) -> None:
            self._video_ended()
            self._video_saved(name, size)

        def failed(exc) -> None:
            self._video_ended()
            if isinstance(exc, Cancelled):
                self._show_status("Video cancelled.")
            else:
                self._show_status(f"Could not save {name}: {exc}")

        self._video_running = True
        self._video_btn.setText("Cancel")
        self._work("Rendering video… 0%", job, landed, failed)
        self._video_timer.start()

    def _tick_video_progress(self) -> None:
        done, total = self._video_progress
        pct = int(100 * done / total) if total else 0
        self._work_message = f"Rendering video… {pct}%"
        self._show_status(self._work_message)

    def _video_ended(self) -> None:
        self._video_timer.stop()
        self._video_running = False
        self._video_btn.setText("Save video…")

    def _video_saved(self, name: str, size) -> None:
        self._show_status(f"Saved {name} — {size[0]} × {size[1]} video")

    def _sync_ring(self) -> None:
        if self._closed or not shiboken6.isValid(self.status_ring):
            return
        on = self._working or self._runner.busy
        if on and self.status_ring.isHidden():
            self.status_ring.set_indeterminate()
        self.status_ring.setVisible(on)

    def done(self, r: int) -> None:
        """Every way out. A compose still running lands on nothing: no paint,
        no file reported, no clipboard set."""
        self._closed = True
        self._text_timer.stop()
        self._runner.cancel()
        self._video_timer.stop()
        if self._video_token is not None:
            self._video_token.cancel()
        if self._before_provider is not None:
            self._persist_wordmark()
        super().done(r)
