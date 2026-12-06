"""Where the user's signature PNG lives. A copy, not a reference: the original
may be on a USB stick or deleted tomorrow, and every export must still work."""
from __future__ import annotations

import os

from PIL import Image

from .settings import resolve_settings_path

MAX_PIXELS = 20_000_000   # a signature is a small mark; a 100 MP file is a mistake


def store_signature(src_path: str, home: str | None = None) -> str:
    """Re-encode `src_path` as PNG into ~/.nocturne/signature/signature.png,
    atomically, and return that path. Re-encoding means PNG, TIFF and WebP are
    all stored the same way. The home comes from `resolve_settings_path`, so the
    sandboxed test HOME applies."""
    config_dir = os.path.dirname(resolve_settings_path(home))
    folder = os.path.join(config_dir, "signature")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, "signature.png")
    tmp = dest + ".tmp"
    with Image.open(src_path) as im:
        im.convert("RGBA").save(tmp, format="PNG")
    os.replace(tmp, dest)
    return dest


def load_signature(path: str) -> "Image.Image | None":
    """RGBA, downscaled if over 20 MP; None if missing or unreadable."""
    try:
        with Image.open(path) as im:
            out = im.convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    w, h = out.size
    if w * h > MAX_PIXELS:
        k = (MAX_PIXELS / (w * h)) ** 0.5
        out = out.resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS)
    return out


def has_alpha(path: str) -> bool:
    """True when the file carries a transparency channel or palette transparency."""
    try:
        with Image.open(path) as im:
            return im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
    except (OSError, ValueError, Image.DecompressionBombError):
        return False
