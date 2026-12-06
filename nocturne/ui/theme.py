from __future__ import annotations

# --- semantic colour tokens ---
BG_0 = "#16171a"     # deepest (canvas)
BG_1 = "#1e1f22"     # window
BG_2 = "#26282c"     # panels / toolbar
BG_3 = "#2f3237"     # inputs / raised
BORDER = "#3c4046"
# A rule INSIDE a panel, dimmer than BORDER on purpose. BORDER is a structural
# edge — the boundary of a card; a divider within one is a weaker separation and
# should read as weaker. Andreas, 2026-09-13: at BORDER "the eye tends to be
# drawn to it". share_dialog had already hand-rolled #33373d for exactly this,
# which is the evidence the dimmer value is the right one; it now has a name.
RULE = "#31343a"
ACCENT = "#4a90e2"   # blue — interactive accent (sliders, focus, Next/advance)
ACCENT_HI = "#5fa0ee"
SUCCESS = "#3fb950"  # green — ticks and "applied" text; button fills use APPLY_FILL
# The green BUTTON fill, darker than SUCCESS (Andreas, 2026-09-26, from a
# Photoshop mock-up: HSB 128/68/73 -> 65). Only one button is lit at a time,
# green Apply or blue Next, so they should be equally loud: SUCCESS measured
# luminance 0.363 against ACCENT's 0.269; this fill is 0.284. Dark ink on it
# is 5.2:1. Ticks and "applied" text keep SUCCESS: small shapes on a dark
# background need the brighter value to read.
APPLY_FILL = "#35a644"       # HSB 128/68/65
APPLY_FILL_HI = "#39b249"    # hover, 128/68/70
APPLY_FILL_DOWN = "#329c40"  # pressed, 128/68/61 — darkest that keeps the ink at 4.5:1 (4.62); the old pressed (#37a247) is the new resting colour
WARNING = "#e3b341"  # amber
DANGER = "#f85149"   # red
# Reset step's text, warm but well short of DANGER. Reset is not dangerous in
# the way DANGER marks — it removes ONE step's commit and asks first — but it is
# the only control on a panel that takes something away, and jump_back has no
# redo. A tint says "different kind of action"; the full red would say "careful"
# about a recovery affordance people should feel free to use, and an unused
# recovery affordance is worse than a slightly bland one.
DANGER_DIM = "#c47a72"
TEXT = "#e6e6e6"
TEXT_DIM = "#8a9099"
TEXT_FAINT = "#5e636b"
# Channel letters and values wherever a figure belongs to one channel (the hover
# pill, the clipping read-out). Tints, not pure hues: see main_window._tinted.
CHANNEL_TINT = {"R": "#ff8a80", "G": "#8fe38f", "B": "#8ab4f8"}
# Opacity for a hand-painted control (curve editor, range handles, stepper)
# while it is disabled. 0.4 lands the brightest strokes (TEXT, the curve) near
# TEXT_FAINT on the dark grounds, matching the stylesheet's :disabled rules.
DISABLED_OPACITY = 0.4


def build_stylesheet() -> str:
    return f"""
* {{ color: {TEXT}; font-size: 14px; }}
QMainWindow, QWidget {{ background-color: {BG_1}; }}
/* The `*` rule makes tooltip text light, but the tooltip's background comes
   from the system palette: white in macOS light mode, so light grey on white
   (GitHub #2). Give tooltips our own surface so they read in either mode. */
QToolTip {{ background-color: {BG_3}; color: {TEXT}; border: 1px solid {BORDER};
    padding: 4px 6px; }}
/* Inside a step card everything lets the card colour through. The global rule
   above paints EVERY widget BG_1, which put a darker rectangle behind every
   label on the BG_2 card (his screenshot, 2026-09-25). Buttons, dropdowns,
   inputs and sliders keep their own surfaces — only plain text and containers
   go transparent. */
QWidget#stepCard QLabel, QWidget#stepCard QWidget#panelBody,
QWidget#stepCard QCheckBox, QWidget#stepCard QRadioButton,
QWidget#stepCard QFrame#panelRule {{ background: transparent; }}
QToolBar {{ background: {BG_2}; border: none; spacing: 4px; padding: 6px; }}
QToolBar::separator {{ background: {BORDER}; width: 1px; margin: 4px 6px; }}
/* 8 px sides, not 10: with text, the never-leave tools + More then fit a
   1280 window (measured 2026-09-26: ~20 px short at 10). */
QToolBar QToolButton {{ padding: 6px 8px; border-radius: 8px; color: {TEXT_DIM}; }}
/* Icons only (Settings ▸ General): tighter, so the whole bar fits at 1280.
   4px sides since Rotate / Flip (2026-11-15): at 5px the bar needed 1161 of its
   1140 px budget at 1280; at 4px 1111 (35 px buttons, was 37). */
QToolBar[iconsOnly="true"] QToolButton {{ padding: 6px 4px; }}
QToolBar QToolButton:hover {{ background: {BG_3}; color: {TEXT}; }}
QToolBar QToolButton:pressed {{ background: {BORDER}; }}
QToolBar QToolButton:checked {{ background: {BG_3}; color: {ACCENT}; }}
QToolBar QToolButton:disabled {{ color: {TEXT_FAINT}; }}

QLabel#stageTitle {{ font-size: 20px; font-weight: 600; color: #ffffff; padding-bottom: 8px; }}

QListWidget {{ background: {BG_2}; border: none; outline: 0; padding: 8px; }}
QListWidget::item {{ padding: 2px; border-radius: 8px; margin: 1px 0; }}
QListWidget::item:selected {{ background: transparent; }}

QComboBox, QLineEdit {{ background: {BG_3}; border: 1px solid {BORDER};
    border-radius: 8px; padding: 6px 10px; }}
QComboBox:focus, QLineEdit:focus {{ border: 1px solid {ACCENT}; }}
/* Locked while a step works (busy_gate.py): every input dims the way a
   disabled button does — the same fill and faint text — so "wait" reads as one
   thing across the panel. Without these the `*` colour above kept disabled
   text at full TEXT and a locked control looked live (measured 2026-10-05:
   0 changed pixels for slider, checkbox and dropdown). */
QComboBox:disabled, QLineEdit:disabled {{ color: {TEXT_FAINT}; background: #2a2c30; }}
QAbstractSpinBox:disabled {{ color: {TEXT_FAINT}; background: #2a2c30; }}

QPushButton {{ background: {BG_3}; border: 1px solid {BORDER}; border-radius: 8px;
    padding: 8px 14px; }}
QPushButton:hover {{ background: #3e4248; }}
QPushButton:pressed {{ background: {BG_2}; }}
QPushButton:disabled {{ color: {TEXT_FAINT}; background: #2a2c30; }}
QPushButton#primary {{ background: {APPLY_FILL}; color: #052611; font-weight: 600; border: none; }}
QPushButton#primary:hover {{ background: {APPLY_FILL_HI}; }}
/* The green fill means "there is an edit to commit". A step with
   nothing pending has no edit to commit, and a colour that is always on carries
   no information — so the green is spent only when it is true. Set ONLY on
   the step-panel apply buttons (see _sync_step_controls); everything else keeps
   the default above. */
QPushButton#primary[pending="false"] {{ background: {BG_3}; color: {TEXT};
                                        border: 1px solid {BORDER}; }}
QPushButton#primary[pending="false"]:hover {{ background: #383b41; }}
QPushButton#primary:pressed {{ background: {APPLY_FILL_DOWN}; }}
/* A plain Apply stays plain while held: turning green under TEXT made the
   label 3.2:1 and a live "applied" status vanish (SUCCESS on green). */
QPushButton#primary[pending="false"]:pressed {{ background: {BG_2}; }}
QPushButton#primary:disabled {{ background: #2a2c30; color: {TEXT_FAINT}; }}
QPushButton#nav {{ background: {ACCENT}; color: #041427; font-weight: 600; border: none; }}
QPushButton#nav:hover {{ background: {ACCENT_HI}; }}
QPushButton#nav:pressed {{ background: #3f80cc; }}
/* Next is lit (ACCENT, above) only when the step is done — its Apply says
   applied / no changes, or it has none — so ONE button is lit at a time: the
   next thing to press (Andreas, 2026-09-26, D2). Unlit it looks like Back but
   stays clickable; the unapplied-changes prompt still guards it. `lit` is set
   in MainWindow._sync_next_light. It keeps #nav's weight and `border: none`,
   so the colour never moves the button. Before
   :disabled — same specificity, and a disabled Next must stay grey. */
QPushButton#nav[lit="false"] {{ background: {BG_3}; color: {TEXT}; }}
QPushButton#nav[lit="false"]:hover {{ background: #3e4248; }}
QPushButton#nav[lit="false"]:pressed {{ background: {BG_2}; }}
QPushButton#nav:disabled {{ background: #2a2c30; color: {TEXT_FAINT}; }}

QGraphicsView {{ background: {BG_0}; border: 1px solid #2c2f34; }}

QSlider::groove:horizontal {{ height: 6px; background: {BG_3}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 3px; }}
QSlider::add-page:horizontal {{ background: {BG_3}; border-radius: 3px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 16px; height: 16px;
    margin: -6px 0; border-radius: 8px; }}
QSlider::handle:horizontal:hover {{ background: {ACCENT_HI}; }}
QSlider::groove:horizontal:disabled {{ background: #2a2c30; }}
QSlider::add-page:horizontal:disabled {{ background: #2a2c30; }}
QSlider::sub-page:horizontal:disabled {{ background: {BORDER}; }}
QSlider::handle:horizontal:disabled {{ background: {TEXT_FAINT}; }}

QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px;
    border: 1px solid {BORDER}; background: {BG_3}; }}
QCheckBox::indicator {{ border-radius: 4px; }}
QRadioButton::indicator {{ border-radius: 8px; }}
QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
    background: {ACCENT}; border: 1px solid {ACCENT}; }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {TEXT_FAINT}; }}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{
    background: #2a2c30; border: 1px solid {BORDER}; }}
QCheckBox::indicator:checked:disabled, QRadioButton::indicator:checked:disabled {{
    background: {TEXT_FAINT}; border: 1px solid {TEXT_FAINT}; }}

QProgressBar {{ background: {BG_3}; border: none; border-radius: 6px; height: 10px;
    text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 6px; }}

QHeaderView::section {{ background: {BG_3}; color: {TEXT_DIM}; border: none;
    padding: 6px 8px; }}
QTableView {{ background: {BG_2}; gridline-color: {BORDER};
    border: 1px solid {BORDER}; border-radius: 8px; }}
QTableView::item:hover {{ background: {BG_3}; }}
/* The frame browser's bar (frame_browser.py): Show is a segmented choice,
   Select is three links. */
QPushButton#segment {{ padding: 3px 10px; border-radius: 6px; }}
QPushButton#segment:checked {{ background: {ACCENT}; color: #041427; font-weight: 600;
    border: none; }}
/* A night's chip in Stack's verdict (verdict_strip.py): a pill, outlined in
   the accent while the night is ticked in. */
QCheckBox#nightChip {{ background: {BG_3}; border: 1px solid {BORDER};
    border-radius: 10px; padding: 1px 8px; }}
QCheckBox#nightChip:checked {{ border-color: {ACCENT}; }}
/* A checkable button that is one of a set of choices (Share's Post as). Plain
   QPushButton:checked is left unstyled on purpose: other checkable buttons
   carry their own look, and a default would restyle all of them. */
QPushButton#choice:checked {{ background: {ACCENT}; color: #041427; font-weight: 600;
    border: 1px solid {ACCENT}; }}
QPushButton#choice:checked:disabled {{ background: #34373c; color: {TEXT_DIM};
    border: 1px solid {BORDER}; }}
/* A level chosen from joined buttons (option_buttons.py: Off | Light | Strong).
   The chosen one is a quiet light fill, not the accent: blue is Next and
   "interactive", and a selected level must not compete with Next. */
QPushButton#level {{ border-radius: 0; padding: 7px 6px; border-left-width: 0; }}
QPushButton#level[seg="first"] {{ border-top-left-radius: 8px; border-bottom-left-radius: 8px;
    border-left-width: 1px; }}
QPushButton#level[seg="last"] {{ border-top-right-radius: 8px; border-bottom-right-radius: 8px; }}
QPushButton#level[seg="only"] {{ border-radius: 8px; border-left-width: 1px; }}
QPushButton#level:checked {{ background: #565b64; color: #ffffff; font-weight: 600; }}
QPushButton#level:checked:disabled {{ background: #34373c; color: {TEXT_DIM}; }}
/* Segment buttons beside the shape grid (shape_picker.py: Orientation, Guides,
   Rotate / Flip), from the approved crop mock-up: separate rounded keys, the
   chosen one tinted with the accent rather than filled with it. */
QPushButton#shapeSeg {{ background: {BG_3}; border: 1px solid #3a3d43; border-radius: 6px;
    padding: 3px 2px; font-size: 12px; }}
QPushButton#shapeSeg:focus {{ border-color: {ACCENT_HI}; }}
QPushButton#shapeSeg:hover {{ border-color: {TEXT_FAINT}; }}
QPushButton#shapeSeg:checked {{ background: rgba(74, 144, 226, 46); border-color: {ACCENT}; }}
/* Levels' Auto reads as SELECTED while the black is still the derived one
   (approved mockup 2026-10-14); unstyled, the indicator was invisible. */
QPushButton#levelsAuto:checked {{ background: rgba(74, 144, 226, 46); border: 1px solid {ACCENT}; }}
QPushButton#shapeSeg:disabled {{ color: {TEXT_FAINT}; border-color: #34373c; }}
QPushButton#shapeSeg:checked:disabled {{ background: rgba(74, 144, 226, 18); border-color: #34373c; }}
/* A one-glyph button in a narrow fixed width (Share's ↺). */
QPushButton#glyph {{ padding: 8px 0; }}
QPushButton#linkButton {{ background: transparent; border: none; color: {ACCENT};
    padding: 3px 4px; }}
QPushButton#linkButton:hover {{ color: {ACCENT_HI}; }}

/* The option groups above a frame list (option_band.py). Plain text inside a
   group lets the group's colour through, as in a step card. */
QFrame#optionGroup {{ background: {BG_2}; border-radius: 7px; }}
QFrame#optionGroup QLabel, QFrame#optionGroup QCheckBox,
QFrame#optionGroup QRadioButton {{ background: transparent; }}
QLabel#optionGroupTitle {{ color: {TEXT_DIM}; font-size: 11px; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 5px; min-height: 24px; }}
QScrollBar::handle:vertical:hover {{ background: #4a4f56; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
/* The same bar lying down. Unstyled, a horizontal one kept the platform's
   light groove and outline (max lightness 191 cocoa, 255 offscreen, against
   65 for the vertical) — a white box under the dark frame list. */
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {BORDER}; border-radius: 5px; min-width: 24px; }}
QScrollBar::handle:horizontal:hover {{ background: #4a4f56; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}

QWidget#stepCard {{ background: {BG_2}; border-radius: 10px; }}
/* The side panel's ONE step card (Ruling R6): the rounded frame holds the
   fixed header and the scrolling controls, and every plain container inside
   it lets the frame colour through — the inner step card included, so there
   is one visible surface, not a card inside a card. */
QFrame#stepFrame {{ background: {BG_2}; border-radius: 10px; }}
QFrame#stepFrame QWidget#stepHeaderSlot, QFrame#stepFrame QWidget#stepHeader,
QFrame#stepFrame QWidget#stepHeader QLabel, QFrame#stepFrame QScrollArea,
QFrame#stepFrame QScrollArea > QWidget, QFrame#stepFrame QScrollArea > QWidget > QWidget,
QFrame#stepFrame QWidget#stepCard
{{ background: transparent; }}
/* "How this works" on the title line: the link is drawn in ACCENT with no
   underline by MainWindow's rich text; this sizes it to sit on the title. */
QLabel#helpHeader {{ font-size: 12px; }}
QLabel#stepDesc {{ color: {TEXT_DIM}; font-size: 12px; padding-bottom: 6px; }}
QLabel#importMeta {{ color: {TEXT}; font-size: 13px; padding-bottom: 6px; }}
QLabel#clipArrow, QLabel#clipLetter, QLabel#clipValue {{ font-size: 13px; }}
QLabel#clipArrow {{ color: {TEXT_DIM}; }}
QLabel#clipLinear {{ color: {TEXT_FAINT}; font-size: 13px; }}
QWidget#welcome {{ background: transparent; }}
QLabel#welcomeTitle {{ font-size: 30px; font-weight: 700; color: #ffffff; }}
QLabel#welcomeTag {{ font-size: 14px; color: {TEXT_DIM}; }}
QLabel#welcomeHint {{ font-size: 12px; color: {TEXT_FAINT}; }}
QLabel#welcomeRecentTitle {{ font-size: 13px; letter-spacing: 1px; color: {TEXT_DIM}; }}
/* The first-launch panel (mock-up C, 2026-10-10). Everything inside lets the
   panel's faint fill through; the global QWidget rule would box each label. */
QFrame#welcomeEmpty {{ border: 1px dashed #3a3d43; border-radius: 12px;
    background: rgba(255, 255, 255, 4); }}
QFrame#welcomeEmpty QLabel {{ background: transparent; border: none; }}
QFrame#welcomeEmpty QFrame#welcomeDrop {{ border: 1px dashed {ACCENT}; border-radius: 10px;
    background: rgba(74, 144, 226, 13); }}
QLabel#welcomeEmptyTitle {{ font-size: 17px; font-weight: 600; color: #ffffff; }}
QLabel#presetDetailsTitle {{ font-size: 17px; font-weight: 600; color: #ffffff; }}
QLabel#welcomeSteps, QLabel#welcomeSample {{ font-size: 13px; color: {TEXT_DIM}; }}
QLabel#welcomeDropMain {{ font-size: 14px; color: {ACCENT}; }}
QLabel#welcomeDropSub {{ font-size: 12px; color: {TEXT_DIM}; }}
QWidget#solveWindow {{ background: {BG_2}; }}
/* The start page's Cancel, a link under the busy text as in mock-up B. */
QPushButton#welcomeCancel {{ background: transparent; border: none; color: {ACCENT};
    padding: 0 8px; }}
QPushButton#welcomeCancel:hover {{ color: {ACCENT_HI}; background: transparent; }}
QPushButton#welcomeCancel:pressed {{ background: transparent; }}
QPushButton#welcomeCancel:disabled {{ color: {TEXT_FAINT}; background: transparent; }}
QLabel#welcomeUpdate {{ font-size: 13px; color: {WARNING}; }}
QLabel#welcomeWarning {{ font-size: 13px; color: {DANGER}; }}
QLabel#dropOverlay {{ background: rgba(20, 22, 26, 215); border: 2px dashed {ACCENT};
    color: {TEXT}; font-size: 18px; }}
QWidget#zoomPill {{ background: {BG_2}; border: 1px solid {BORDER}; border-radius: 14px; }}
QWidget#zoomPill QPushButton {{ background: transparent; border: none; color: {TEXT};
    font-size: 15px; padding: 0; }}
QWidget#zoomPill QPushButton:hover {{ color: {ACCENT}; }}
QWidget#zoomPill QPushButton:pressed {{ background: transparent; color: {ACCENT_HI}; }}
/* No font-variant-numeric here: Qt Style Sheets implement a SUBSET of CSS and
   reject it with 'Unknown property font-variant-numeric' on every widget the
   sheet is applied to. The label carries a fixed width instead, which is what
   actually stops the pill jittering.

   And these are C-style comments, not '#'. Qt has no '#' comment syntax: it
   parses such a line as a SELECTOR, which silently swallows every rule after it
   until the rule block closes. That is not hypothetical: the '#' version of
   this very comment ate QLabel#zoomLevel, QFrame#panelRule and all three
   QPushButton#resetStep rules for several hours on 2026-09-13, which is why the
   panel divider looked "too bright": it was falling back to Qt's default frame
   colour, not to ours. */
QLabel#zoomLevel {{ color: {TEXT_DIM}; font-size: 12px; }}
QFrame#panelRule {{ color: {RULE}; }}
/* Tinted TEXT and border, never a filled red: this button is disabled most of
   the time (main_window enables it only when the step has something to undo),
   and a filled danger colour would make the quietest control on the panel the
   loudest thing on it — beside an Apply button that is meant to be the hero.
   The disabled state deliberately keeps the ordinary muted grey. */
QPushButton#resetStep {{ color: {DANGER_DIM}; border-color: {DANGER_DIM}; }}
QPushButton#resetStep:hover {{ color: {DANGER}; border-color: {DANGER}; }}
QPushButton#resetStep:disabled {{ color: {TEXT_FAINT}; border-color: {BORDER}; }}
/* The visual stretch picker: the PICTURE is the button, so it must not look
   like one. Flat and transparent at rest, with the accent appearing on hover
   and focus — the only cue that the six previews are clickable, since the
   "Use this one" buttons that used to say so were removed on 2026-09-14. */
QPushButton#pickPanel {{ background: transparent; border: 2px solid transparent;
    border-radius: 6px; padding: 0; }}
QPushButton#pickPanel:hover {{ border-color: {ACCENT}; }}
QPushButton#pickPanel:focus {{ border-color: {ACCENT_HI}; }}
/* A consequence, not a scolding: an unlinked stretch annihilates a photometric
   calibration (measured 0.0004 of a level), so the panel that would discard it
   says so. Amber, not red — it is a real cost, not a mistake. */
QLabel#pickCaveat {{ color: {WARNING}; font-size: 11px; }}
/* Export's options card: what the chosen format supports, grouped. */
/* Transparent like every other card surface: the step frame is already BG_2,
   and an opaque fill here put a different colour behind its labels than the
   card test (and the eye) expects. Plain containers inside a step card -- a
   switch row, the signature block -- let it through too. */
QFrame#optionsCard {{ background: transparent; border: 1px solid {RULE}; border-radius: 8px; }}
QWidget#stepCard QWidget#panelHost, QWidget#stepCard QWidget#switchRow,
QWidget#stepCard QFrame#signatureBlock {{ background: transparent; }}
QLabel#panelSectionLabel {{ color: {TEXT_DIM}; font-size: 11px; font-weight: 600; letter-spacing: 1px; }}
/* What a bipolar slider's two ends do (Levels' colour black points). */
QLabel#sliderEnd {{ color: {TEXT_FAINT}; font-size: 11px; }}
QFrame#objectListPanel {{ background: rgba(16, 22, 33, 0.94); border: 1px solid {BORDER};
    border-radius: 10px; }}
QLabel#objectListTitle {{ color: {TEXT}; font-size: 12px; font-weight: 600; }}
QPushButton#objectListClose {{ color: {TEXT_DIM}; border: none; background: transparent;
    font-size: 13px; }}
QPushButton#objectListClose:hover {{ color: {TEXT}; }}
QListWidget#objectList {{ background: transparent; color: {TEXT}; font-size: 12px;
    border: none; outline: none; }}
QListWidget#objectList::item {{ padding: 4px 10px; border-radius: 4px; }}
QListWidget#objectList::item:hover {{ background: {BG_2}; }}
QListWidget#objectList::item:selected {{ background: {BORDER}; color: {TEXT}; }}
QLabel#readoutPill {{ background: {BG_2}; border: 1px solid {BORDER}; border-radius: 12px;
    color: {TEXT}; font-size: 12px; padding: 4px 10px; }}
QPushButton#solveHeader {{ background: transparent; border: none; text-align: left;
    font-weight: 600; padding: 6px 2px; }}
QPushButton#solveHeader:hover {{ color: {ACCENT}; background: transparent; }}
QPushButton#solveHeader:pressed {{ background: transparent; }}
QLabel#solveResultCard {{ color: {TEXT_DIM}; font-size: 12px; padding: 4px 0 8px 0; }}
QLabel#aboutWordmark {{ font-size: 34px; font-weight: 700; color: #ffffff; padding: 10px; }}
QLabel#aboutBody {{ font-size: 13px; color: {TEXT}; padding: 4px 12px; }}
QScrollArea {{ border: none; background: {BG_1}; }}
"""


def apply_dark_theme(app) -> None:
    app.setStyle("Fusion")
    app.setStyleSheet(build_stylesheet())
