import os

import numpy as np
from PIL import Image

from nocturne.signature_store import has_alpha, load_signature, store_signature


def _png(path, mode="RGBA", size=(40, 20)):
    Image.new(mode, size, (255, 0, 0, 128) if mode == "RGBA" else (255, 0, 0)).save(path)
    return str(path)


def test_store_copies_into_nocturne_dir_and_replaces(tmp_path):
    home = tmp_path / "home"
    a = _png(tmp_path / "a.png", size=(40, 20))
    dest = store_signature(a, home=str(home))
    assert dest == str(home / ".nocturne" / "signature" / "signature.png")
    b = _png(tmp_path / "b.png", size=(10, 30))
    dest2 = store_signature(b, home=str(home))
    os.remove(b)
    assert dest2 == dest
    im = load_signature(dest)
    assert im is not None and im.size == (10, 30)
    assert not os.path.exists(dest + ".tmp")


def test_store_reencodes_tiff_to_png(tmp_path):
    src = tmp_path / "s.tiff"
    Image.new("RGB", (8, 8), (0, 255, 0)).save(src)
    dest = store_signature(str(src), home=str(tmp_path / "h"))
    with Image.open(dest) as im:
        assert im.format == "PNG"


def test_load_missing_returns_none(tmp_path):
    assert load_signature(str(tmp_path / "nope.png")) is None
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a png")
    assert load_signature(str(bad)) is None


def test_load_downscales_over_20mp(tmp_path, monkeypatch):
    import nocturne.signature_store as ss
    monkeypatch.setattr(ss, "MAX_PIXELS", 1000)
    p = _png(tmp_path / "big.png", size=(200, 100))
    im = load_signature(p)
    assert im.size[0] * im.size[1] <= 1000
    assert abs(im.size[0] / im.size[1] - 2.0) < 0.1


def test_has_alpha(tmp_path):
    assert has_alpha(_png(tmp_path / "a.png", "RGBA"))
    assert not has_alpha(_png(tmp_path / "b.png", "RGB"))
    assert not has_alpha(str(tmp_path / "missing.png"))


def test_load_signature_is_cached_on_path_mtime_size(tmp_path, monkeypatch):
    from PIL import Image
    from nocturne import signature_store as st
    p = tmp_path / "s.png"
    Image.new("RGBA", (10, 4), (1, 2, 3, 255)).save(p)
    opens = []
    real = Image.open
    monkeypatch.setattr(st.Image, "open", lambda *a, **k: (opens.append(1), real(*a, **k))[1])
    a = st.load_signature(str(p))
    b = st.load_signature(str(p))
    assert len(opens) == 1, "second load is served from the cache"
    a.thumbnail((2, 2))                      # a caller editing its copy ...
    assert st.load_signature(str(p)).size == (10, 4) == b.size   # ... leaves the cache whole
    Image.new("RGBA", (12, 4), (9, 9, 9, 255)).save(p)           # changed file: re-read
    assert st.load_signature(str(p)).size == (12, 4)
    assert len(opens) == 2


def test_store_into_a_given_folder_never_touches_home(tmp_path):
    folder = tmp_path / "win" / "signature"
    a = _png(tmp_path / "a.png")
    dest = store_signature(a, folder=str(folder))
    assert dest == str(folder / "signature.png") and os.path.isfile(dest)
