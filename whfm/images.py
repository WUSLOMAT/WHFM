"""Screenshot display files: sRGB WebP variants for cards, details and the large view."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import os

from PIL import Image, ImageCms, ImageFilter, ImageOps

# WebP quality, unsharp amount and sigma. Sharpening uses the same
# unsharp-mask parameters as ImageMagick's -unsharp 0xSigma+Amount+0 (radius = sigma,
# percent = amount * 100, threshold 0), rendered by Pillow; pixel equality with ImageMagick
# has not been compared.
PROFILES = {"1x": (88, 0.75, 0.60), "gr": (81, 0.75, 0.64)}
# "gr" is the large view and detail 2x; "480" is card 1x. "960" serves card 2x and detail 1x;
# as one file for several roles it deliberately uses the higher-quality 1x values. No version
# exceeds LONG_EDGE, so tall images and panoramas stay within the large-view size. Versions
# that end up with the same pixel size share one file, encoded with the higher-quality values
# of the roles it serves. The long edge of the large view is a setting (1080 to 2560, 1920 by default).
LONG_EDGE = 1920
LARGE_SIZES = (1080, 1600, 1920, 2560)
VARIANTS = (("gr", None, "long", "gr"), ("960", 960, "width", "1x"), ("480", 480, "width", "1x"))
# Pillow opens only these; other formats (EPS, for example, which would start Ghostscript) are never tried. A JPEG with
# further images appended (MPO: phone photos with an Ultra HDR gain map, some cameras) comes through "JPEG" as format MPO:
# Pillow opens its first image, the photo itself, and a kept original is the received JPEG.
INPUT_FORMATS = ("PNG", "JPEG", "WEBP", "GIF", "AVIF", "BMP", "TIFF")
EXTENSIONS = {"PNG": "png", "JPEG": "jpg", "MPO": "jpg", "WEBP": "webp", "GIF": "gif", "AVIF": "avif", "BMP": "bmp", "TIFF": "tif"}
SRGB = ImageCms.createProfile("sRGB")


class ImageError(ValueError):
    pass


def ahead(function, items):
    """The results in order, a few of them worked out in advance: pictures are decoded outside Python's lock, so reading the
    large ones takes a third of the time. At most nine are held at once."""
    workers = min(4, os.cpu_count() or 1)
    with ThreadPoolExecutor(workers) as pool:
        waiting = deque()
        for item in items:
            waiting.append(pool.submit(function, item))
            if len(waiting) > 2 * workers:
                yield waiting.popleft().result()
        while waiting:
            yield waiting.popleft().result()


def target_size(size, limit, rule, long_edge=LONG_EDGE):
    width, height = size
    edge = max(width, height)
    scale = min(1, limit / (edge if rule == "long" else width), long_edge / edge)
    return max(1, round(width * scale)), max(1, round(height * scale))


def to_srgb(image, icc):
    has_alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
    alpha = image.convert("RGBA").getchannel("A") if has_alpha else None
    if alpha is not None and alpha.getextrema() == (255, 255):
        alpha = None  # Screenshots are often RGBA with a fully opaque channel; encoding it only costs bytes.
    converted = None
    if icc:
        base = image if image.mode in ("RGB", "CMYK", "L") else image.convert("RGB")
        try:
            converted = ImageCms.profileToProfile(base, ImageCms.ImageCmsProfile(BytesIO(icc)), SRGB, outputMode="RGB")
        except (ImageCms.PyCMSError, OSError, ValueError, TypeError):
            converted = None  # An unusable embedded profile falls back to treating the pixels as sRGB.
    converted = converted or image.convert("RGB")
    if alpha is not None:
        converted.putalpha(alpha)
    return converted


def encode(image, size, profile):
    quality, amount, sigma = PROFILES[profile]
    if image.size != size:
        # Only reduced images are sharpened; a file kept at its own size stays as it is.
        image = image.resize(size, Image.Resampling.LANCZOS)
        image = image.filter(ImageFilter.UnsharpMask(radius=sigma, percent=round(amount * 100), threshold=0))
    buffer = BytesIO()
    image.save(buffer, "WEBP", quality=quality, method=6)
    return buffer.getvalue()


def original_facts(data):
    """Format, file extension and the size as shown (after the EXIF rotation) of a received image."""
    try:
        with Image.open(BytesIO(data), formats=INPUT_FORMATS) as source:
            width, height = source.size
            if source.getexif().get(0x0112) in (5, 6, 7, 8):  # rotated by a quarter turn
                width, height = height, width
            return {"format": source.format, "extension": EXTENSIONS[source.format], "width": width, "height": height}
    except Exception as error:  # Pillow's decoders raise many kinds, ValueError and struct.error among them
        raise ImageError("invalid_image") from error


def decode(data):
    try:
        with Image.open(BytesIO(data), formats=INPUT_FORMATS) as source:
            icc = source.info.get("icc_profile")
            return to_srgb(ImageOps.exif_transpose(source), icc)
    except Exception as error:  # Pillow's decoders raise many kinds, ValueError and struct.error among them
        raise ImageError("invalid_image") from error


def cover_edge(header):
    """Long edge from the first 30 bytes of a WebP, for the ZIP estimate only."""
    if len(header) < 30 or header[:4] != b"RIFF" or header[8:12] != b"WEBP":
        return 0
    tag = header[12:16]
    if tag == b"VP8 ":
        return max(int.from_bytes(header[i:i + 2], "little") & 0x3fff for i in (26, 28))
    if tag == b"VP8X":
        return 1 + max(int.from_bytes(header[i:i + 3], "little") for i in (24, 27))
    if tag == b"VP8L":
        bits = int.from_bytes(header[21:25], "little")
        return 1 + max(bits & 0x3fff, (bits >> 14) & 0x3fff)
    return 0


def make_folder_cover(data):
    """One independent WebP with the card's 960 px profile."""
    image = decode(data)
    return encode(image, target_size(image.size, 960, "width"), "1x")


def make_variants(data, long_edge=LONG_EDGE):
    """Return {name: {"width", "height", "data" | "share"}} from one received image; the large view "gr" gets
    long_edge pixels on its longer side at most."""
    image = decode(data)
    sizes = {name: target_size(image.size, limit or long_edge, rule, long_edge) for name, limit, rule, _ in VARIANTS}
    owners, profiles = {}, {}
    for name, _, _, profile in VARIANTS:
        size = sizes[name]
        owners.setdefault(size, name)
        if size not in profiles or PROFILES[profile][0] > PROFILES[profiles[size]][0]:
            profiles[size] = profile
    variants = {}
    for name, _, _, _ in VARIANTS:
        size = sizes[name]
        variant = {"width": size[0], "height": size[1]}
        if owners[size] == name:
            variant["data"] = encode(image, size, profiles[size])
        else:
            variant["share"] = owners[size]
        variants[name] = variant
    return variants
