"""Where the user's signature PNG lives. A copy, not a reference: the original
may be on a USB stick or deleted tomorrow, and every export must still work."""
from __future__ import annotations

import os

from PIL import Image

from .settings import resolve_settings_path

MAX_PIXELS = 20_000_000   # a signature is a small mark; a 100 MP file is a mistake


def store_signature(src_path: str, home: str | None = None,
                    folder: str | None = None) -> str:
    """Re-encode `src_path` as PNG into `folder`/signature.png, atomically, and
    return that path. Re-encoding means PNG, TIFF and WebP are all stored the
    same way. The app passes the folder beside the window's settings file (as
    the cache and presets do, so a sandboxed window stays in its sandbox); with
    none, it is ~/.nocturne/signature/."""
    if folder is None:
        config_dir = os.path.dirname(resolve_settings_path(home))
        folder = os.path.join(config_dir, "signature")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, "signature.png")
    tmp = dest + ".tmp"
    with Image.open(src_path) as im:
        im.convert("RGBA").save(tmp, format="PNG")
    os.replace(tmp, dest)
    return dest


_cache: tuple | None = None   # (key, image): one signature is in use at a time


def load_signature(path: str) -> "Image.Image | None":
    """RGBA, downscaled if over 20 MP; None if missing or unreadable.

    Cached on (path, mtime, size): the Export canvas re-renders the layer on
    every slider tick, and decoding the PNG each time made the drag stutter.
    A copy is returned, so a caller that edits it (thumbnail() does) cannot
    poison the cache."""
    global _cache
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_mtime_ns, st.st_size)
    if _cache is not None and _cache[0] == key:
        return _cache[1].copy()
    try:
        with Image.open(path) as im:
            out = im.convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    w, h = out.size
    if w * h > MAX_PIXELS:
        k = (MAX_PIXELS / (w * h)) ** 0.5
        out = out.resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS)
    _cache = (key, out)
    return out.copy()


def has_alpha(path: str) -> bool:
    """True when the file carries a transparency channel or palette transparency."""
    try:
        with Image.open(path) as im:
            return im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
    except (OSError, ValueError, Image.DecompressionBombError):
        return False
