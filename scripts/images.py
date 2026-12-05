"""Tinified, right-sized copies ("variants") of the site's images.

The site never serves a source image. Every <img> points at variants made
for the size it is shown at, so a 4 MB phone photo becomes a few KB of
avatar:

  team photos     assets/team/<slug>.*       -> assets/team/thumbs/      96, 192, 288, 480 px squares
  project images  assets/projects/<slug>.*   -> assets/projects/thumbs/  480, 960 px wide
  other local images in data.json            -> <their folder>/thumbs/   480, 960 px wide
  blog images     (drafts, via publish_blog.py) -> assets/blogs/<slug>/  480, 960, 1440 px wide
  share cards     team photos / project images -> <their folder>/cards/  1200x630 (og:image)

"Tinified" the way TinyPNG/TinyJPG do it: each image becomes a progressive
JPEG or a 256-colour PNG (libimagequant, the pngquant engine, with
dithering), whichever is smaller for it, so photos and smooth artwork end up
as JPEGs and diagrams, screenshots and flat graphics as crisp PNGs, whatever
format the source was saved in. Images with real transparency always stay
PNGs. EXIF data is dropped
after the orientation it records is applied, so phone photos don't publish
the GPS position they were taken at, and colours are converted to sRGB.

Variant names carry their size and a hash of the source and the recipe, e.g.
assets/team/thumbs/jane-doe.192x192.3f2a9c1b07.jpg. A variant is made once
and then reused; a changed photo gets new names, so no cache ever shows the
old one; and Pillow is only needed when something new has to be made.
"""
import glob
import hashlib
import io
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

RECIPE = "1"  # bump to remake every variant
JPEG_QUALITY = 80
# Portraits are cropped to a square around this point of their height (faces
# sit in the upper part of most portraits).
PORTRAIT_FOCUS = 0.3

PERSON_WIDTHS = (96, 192, 288, 480)  # 72-96px avatars at 1-3x; 480 for search engines
HERO_WIDTHS = (480, 960)
BLOG_WIDTHS = (480, 960, 1440)

NAME_RE = re.compile(r"^.+\.(\d+)x(\d+)\.[0-9a-f]{10}\.(jpg|png)$")
PASSTHROUGH = (".gif", ".svg")  # animated or vector: served as they are

_used = set()  # repo-relative paths of every variant handed out this run


def _rel(path):
    path = Path(path).resolve()
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:  # e.g. a blog draft's image kept outside the repo
        return str(path)


def is_local_image(path):
    return bool(path) and not re.match(r"^https?://", str(path)) and Path(path).suffix.lower() not in PASSTHROUGH


def variants(src, widths, square=False, out_dir=None):
    """Variants of `src` (a path relative to the repo root, or absolute) at
    each width, made if missing. Returns [{"src", "w", "h"}], smallest first,
    with repo-relative paths. Sources are never upscaled, so a small source
    can yield fewer variants than widths asked for."""
    src_path = Path(src) if Path(src).is_absolute() else ROOT / src
    out_dir = Path(out_dir) if out_dir else src_path.parent / "thumbs"
    stem = src_path.stem
    base = f"{hashlib.sha1(src_path.read_bytes()).hexdigest()}|{RECIPE}|{int(square)}|{JPEG_QUALITY}"

    found, missing = {}, []
    for width in sorted(set(widths)):
        digest = hashlib.sha1(f"{base}|{width}".encode()).hexdigest()[:10]
        pattern = f"{glob.escape(str(out_dir))}/{glob.escape(stem)}.*x*.{digest}.*"
        matches = [Path(p) for p in glob.glob(pattern)]
        matches = [p for p in matches if NAME_RE.match(p.name)]
        if matches:
            found[width] = matches[0]
        else:
            missing.append((width, digest))
    if missing:
        found.update(_make(src_path, out_dir, stem, missing, square))

    out, seen = [], set()
    for width in sorted(found):
        path = found[width]
        w, h = (int(x) for x in NAME_RE.match(path.name).groups()[:2])
        rel = _rel(path)
        _used.add(rel)
        if w not in seen:  # a small source gives the same size for several widths
            seen.add(w)
            out.append({"src": rel, "w": w, "h": h})
    return out


def _make(src_path, out_dir, stem, wanted, square):
    try:
        from PIL import Image
    except ImportError:
        raise SystemExit(f"Making thumbnails of {_rel(src_path)} needs Pillow: pip install pillow")
    im = _prepare(src_path, square)
    fmt = "png" if im.mode == "RGBA" else _best_format(im)
    out_dir.mkdir(parents=True, exist_ok=True)
    made = {}
    for width, digest in wanted:
        small = _resized(im, width, square)
        path = out_dir / f"{stem}.{small.width}x{small.height}.{digest}.{fmt}"
        path.write_bytes(_encode(small, fmt))
        print(f"  made {_rel(path)} ({max(1, path.stat().st_size // 1024)} KB)")
        made[width] = path
    return made


def _resized(im, width, square):
    from PIL import Image

    tw = min(width, im.width)
    th = tw if square else max(1, round(im.height * tw / im.width))
    return im.resize((tw, th), Image.LANCZOS, reducing_gap=3.0) if (tw, th) != im.size else im


def _encode(im, fmt):
    buf = io.BytesIO()
    if fmt == "png":
        _quantize(im).save(buf, "PNG", optimize=True)
    else:
        im.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
    return buf.getvalue()


def _best_format(im):
    """"jpg" or "png", whichever is smaller for this image at 480px. Tried on
    real images, this picks JPEG for photos and smooth gradients (3-5x
    smaller) and PNG for diagrams and screenshots (crisper and smaller)."""
    test = _resized(im, 480, False)
    return "png" if len(_encode(test, "png")) < len(_encode(test, "jpg")) else "jpg"


def _prepare(src_path, square):
    """Open, apply EXIF orientation, convert to sRGB RGB/RGBA, square-crop."""
    from PIL import Image, ImageOps

    im = Image.open(src_path)
    im.load()
    im = ImageOps.exif_transpose(im)
    has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
    mode = "RGBA" if has_alpha else "RGB"
    icc = im.info.get("icc_profile")
    im = im.convert(mode)
    if icc:
        try:
            from PIL import ImageCms

            im = ImageCms.profileToProfile(
                im, ImageCms.ImageCmsProfile(io.BytesIO(icc)), ImageCms.createProfile("sRGB"), outputMode=mode
            )
        except Exception:  # an odd profile shouldn't stop the build; colours may be a touch off
            pass
    if mode == "RGBA" and im.getchannel("A").getextrema()[0] == 255:
        im = im.convert("RGB")  # an alpha channel with no transparency in it: treat as a photo
    if square:
        w, h = im.size
        side = min(w, h)
        left = (w - side) // 2
        top = int((h - side) * PORTRAIT_FOCUS) if h > w else (h - side) // 2
        im = im.crop((left, top, left + side, top + side))
    return im


def _quantize(im):
    from PIL import Image, features

    method = Image.Quantize.LIBIMAGEQUANT if features.check("libimagequant") else Image.Quantize.FASTOCTREE
    return im.quantize(colors=256, method=method)


# ---------- share cards (og:image / twitter:image, steering D-40) ----------
# A person's page shares a 1200x630 card of their face: the photo as a large
# circle in the middle of a blurred, darkened copy of itself, with the hub
# logo as a badge on the circle's edge. Everything that matters sits in the
# centre square, so apps that crop link previews to a square (WhatsApp) still
# show the face and the logo. A project with an image shares that image,
# cover-cropped, with the logo badge in the corner. No text is drawn: the
# preview's title and description carry the words, and the build needs no fonts.

CARD_SIZE = (1200, 630)
CARD_RECIPE = "2"
CARD_QUALITY = 82
LOGO = ROOT / "assets" / "logo.png"
BG = (10, 10, 10)
CYAN = (107, 232, 255)


def share_card(src, kind):
    """The share card for `src` (kind "person" or "image"), made if missing:
    {"src", "w", "h"} with a repo-relative path in <src folder>/cards/."""
    src_path = Path(src) if Path(src).is_absolute() else ROOT / src
    out_dir = src_path.parent / "cards"
    w, h = CARD_SIZE
    key = f"{hashlib.sha1(src_path.read_bytes()).hexdigest()}|{hashlib.sha1(LOGO.read_bytes()).hexdigest()}|{CARD_RECIPE}|{kind}|{CARD_QUALITY}"
    digest = hashlib.sha1(key.encode()).hexdigest()[:10]
    path = out_dir / f"{src_path.stem}.{w}x{h}.{digest}.jpg"
    if not path.exists():
        try:
            from PIL import Image  # noqa: F401
        except ImportError:
            raise SystemExit(f"Making the share card of {_rel(src_path)} needs Pillow: pip install pillow")
        out_dir.mkdir(parents=True, exist_ok=True)
        card = _person_card(src_path) if kind == "person" else _image_card(src_path)
        card.save(path, "JPEG", quality=CARD_QUALITY, optimize=True, progressive=True)
        print(f"  made {_rel(path)} ({max(1, path.stat().st_size // 1024)} KB)")
    rel = _rel(path)
    _used.add(rel)
    return {"src": rel, "w": w, "h": h}


def default_person_card():
    """The share card for a person without a photo: the site's default person
    icon (DEFAULT_AVATAR in site_content.py) in the same ringed circle, with
    the logo badge. One file shared by everyone without a photo."""
    w, h = CARD_SIZE
    key = f"{hashlib.sha1(LOGO.read_bytes()).hexdigest()}|{CARD_RECIPE}|default-person|{CARD_QUALITY}"
    digest = hashlib.sha1(key.encode()).hexdigest()[:10]
    out_dir = ROOT / "assets" / "team" / "cards"
    path = out_dir / f"default-person.{w}x{h}.{digest}.jpg"
    if not path.exists():
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            raise SystemExit("Making the default share card needs Pillow: pip install pillow")
        out_dir.mkdir(parents=True, exist_ok=True)
        card = Image.new("RGB", CARD_SIZE, BG)
        face_d, ring = 540, 6
        cx, cy = w // 2, h // 2
        outer = face_d + 2 * ring
        card.paste(Image.new("RGB", (outer, outer), CYAN), (cx - outer // 2, cy - outer // 2), _circle_mask(outer))
        # Inside: the avatar's tinted disc with the person icon (24-unit viewBox,
        # drawn at 56% of the circle like the site's .avatar), supersampled.
        ss = 4
        disc = Image.new("RGB", (face_d * ss, face_d * ss), tuple(round(BG[i] + (CYAN[i] - BG[i]) * 0.12) for i in range(3)))
        d = ImageDraw.Draw(disc)
        unit = face_d * ss * 0.56 / 24
        ox = oy = face_d * ss * 0.22
        P = lambda x, y: (ox + x * unit, oy + y * unit)
        r = 4.2 * unit
        d.ellipse((*P(12 - 4.2, 8 - 4.2), *P(12 + 4.2, 8 + 4.2)), fill=CYAN)
        d.pieslice((*P(3.6, 21.2 - 8.4), *P(20.4, 21.2 + 8.4)), 180, 360, fill=CYAN)
        disc = disc.resize((face_d, face_d), Image.LANCZOS)
        card.paste(disc, (cx - face_d // 2, cy - face_d // 2), _circle_mask(face_d))
        badge_d = 150
        off = int(face_d / 2 * 0.7071)
        badge = _logo_badge(badge_d)
        card.paste(badge, (cx + off - badge_d // 2, cy + off - badge_d // 2), badge)
        card.save(path, "JPEG", quality=CARD_QUALITY, optimize=True, progressive=True)
        print(f"  made {_rel(path)} ({max(1, path.stat().st_size // 1024)} KB)")
    rel = _rel(path)
    _used.add(rel)
    return {"src": rel, "w": w, "h": h}


def _cover(im, size, focus=0.5):
    """Scale `im` to cover `size`, cropping the overflow (vertically around `focus`)."""
    from PIL import Image

    tw, th = size
    scale = max(tw / im.width, th / im.height)
    rw, rh = max(tw, round(im.width * scale)), max(th, round(im.height * scale))
    im = im.resize((rw, rh), Image.LANCZOS)
    left, top = (rw - tw) // 2, int((rh - th) * focus)
    return im.crop((left, top, left + tw, top + th))


def _circle_mask(diameter, ss=4):
    """An anti-aliased circular mask (drawn at `ss`x and scaled down)."""
    from PIL import Image, ImageDraw

    big = Image.new("L", (diameter * ss, diameter * ss), 0)
    ImageDraw.Draw(big).ellipse((0, 0, diameter * ss - 1, diameter * ss - 1), fill=255)
    return big.resize((diameter, diameter), Image.LANCZOS)


def _logo_badge(diameter, ring=4):
    """The hub logo on a white disc with a cyan ring, as RGBA."""
    from PIL import Image

    badge = Image.new("RGBA", (diameter, diameter), (0, 0, 0, 0))
    badge.paste(Image.new("RGBA", (diameter, diameter), CYAN + (255,)), (0, 0), _circle_mask(diameter))
    inner = diameter - 2 * ring
    badge.paste(Image.new("RGBA", (inner, inner), (255, 255, 255, 255)), (ring, ring), _circle_mask(inner))
    logo = Image.open(LOGO).convert("RGBA")
    logo = logo.crop(logo.getbbox())
    side = int(inner * 0.74)
    scale = min(side / logo.width, side / logo.height)
    logo = logo.resize((max(1, round(logo.width * scale)), max(1, round(logo.height * scale))), Image.LANCZOS)
    badge.alpha_composite(logo, ((diameter - logo.width) // 2, (diameter - logo.height) // 2))
    return badge


def _person_card(src_path):
    from PIL import Image, ImageFilter

    w, h = CARD_SIZE
    im = _prepare(src_path, square=True).convert("RGB")
    bg = _cover(im, CARD_SIZE, focus=0.35).filter(ImageFilter.GaussianBlur(32))
    card = Image.blend(bg, Image.new("RGB", CARD_SIZE, BG), 0.6)

    face_d, ring = 540, 6
    cx, cy = w // 2, h // 2
    outer = face_d + 2 * ring
    card.paste(Image.new("RGB", (outer, outer), CYAN), (cx - outer // 2, cy - outer // 2), _circle_mask(outer))
    face = im.resize((face_d, face_d), Image.LANCZOS)
    card.paste(face, (cx - face_d // 2, cy - face_d // 2), _circle_mask(face_d))

    badge_d = 150
    off = int(face_d / 2 * 0.7071)  # 45° down-right on the face circle's edge
    bx, by = cx + off - badge_d // 2, cy + off - badge_d // 2
    card.paste(_logo_badge(badge_d), (bx, by), _logo_badge(badge_d))
    return card


def _image_card(src_path):
    """The whole image (nothing cropped: project images often carry their
    own title) fitted over a blurred, darkened copy of itself."""
    from PIL import Image, ImageFilter

    w, h = CARD_SIZE
    im = _prepare(src_path, square=False).convert("RGB")
    bg = _cover(im, CARD_SIZE).filter(ImageFilter.GaussianBlur(32))
    card = Image.blend(bg, Image.new("RGB", CARD_SIZE, BG), 0.6)
    scale = min(w / im.width, h / im.height)
    fit = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
    card.paste(fit, ((w - fit.width) // 2, (h - fit.height) // 2))
    badge_d = 136
    badge = _logo_badge(badge_d)
    card.paste(badge, (w - badge_d - 28, h - badge_d - 28), badge)
    return card


def srcset(items, prefix=""):
    return ", ".join(f"{prefix}{v['src']} {v['w']}w" for v in items)


def largest(items, at_most=None):
    """The largest variant, or the largest no wider than `at_most`."""
    fitting = [v for v in items if at_most is None or v["w"] <= at_most]
    return (fitting or items[:1])[-1]


def used_names(folder):
    """File names in `folder` of the variants handed out so far this run."""
    folder = Path(folder).resolve()
    return {Path(rel).name for rel in _used if (ROOT / rel).resolve().parent == folder}


def cleanup(folders):
    """Delete variants in these folders that nothing used this run (their
    source was replaced or removed). Returns the deleted paths."""
    removed = []
    for folder in folders:
        folder = ROOT / folder
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if NAME_RE.match(path.name) and _rel(path) not in _used:
                path.unlink()
                removed.append(_rel(path))
    return removed
