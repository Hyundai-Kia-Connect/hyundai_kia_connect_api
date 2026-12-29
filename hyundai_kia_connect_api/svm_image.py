"""SVM image rendering: segment crops, fisheye dewarp, JPEG encode.

The SVM image is a single composite JPEG containing 5 segments side-by-side,
in order: FRONT, REAR, LEFT, RIGHT, TOP (bird's-eye). Segment widths come
from SVMDetails.image_sizes (cameras use image_sizes[2], TOP uses
image_sizes[4]; 4*image_sizes[2] + image_sizes[4] == image_sizes[0]). The 4
camera segments are raw fisheye; TOP is already rectilinear.

High-level entry point: render_views() returns all 5 views as JPEG bytes in
one call. The low-level helpers are public for power consumers (panoramic
viewers).

Pillow is optional (the ``image`` extra); imports are lazy so the module
imports without it. Missing Pillow raises ImportError with an install hint.
A low-level dewarp failure (bad FOV, missing calibration) falls back to the
raw fisheye crop. JPEG encoding is quality 100, 4:4:4 so the car's
JPEG stays the only lossy generation.
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from .svm import SVMDetails

if TYPE_CHECKING:
    from PIL import Image

# Tool-agnostic: not every consumer installs with pip (uv, poetry, conda, or
# Home Assistant's manifest-driven installer); pip is only an example.
IMAGE_EXTRA_HINT = (
    "install the hyundai_kia_connect_api[image] extra "
    "(e.g. pip install 'hyundai_kia_connect_api[image]')"
)


# Dewarp grid spacing in output pixels; smaller is more exact but slower.
_MESH_STEP = 32


@dataclass(frozen=True)
class SVMView:
    """One SVM composite segment (library-level: no presentation concerns)."""

    key: str
    width_index: int  # index into SVMDetails.image_sizes for this segment's width


# Order matches the composite layout: FRONT(0), REAR(1), LEFT(2), RIGHT(3),
# TOP(4). Cameras (F/R/L/R) use image_sizes[2] for width; TOP (bird's-eye)
# uses image_sizes[4].
VIEWS: tuple[SVMView, ...] = (
    SVMView("front", 2),
    SVMView("rear", 2),
    SVMView("left", 2),
    SVMView("right", 2),
    SVMView("top", 4),
)


def camera_fov_deg(
    valid_angle_of_view: tuple[float, ...] | None, order: int
) -> float | None:
    """Best-effort horizontal FOV (degrees) for one SVM camera.

    validAngleOfView = 4 cams x 7 floats, [order, h_fov, v_fov, ...4 more].
    Returns None for TOP (order 4) or an absent/malformed field so the caller
    falls back to serving the raw fisheye.
    """
    if not valid_angle_of_view or not 0 <= order <= 3:
        return None
    # Require the full 4-camera layout; a shorter array means we would be
    # indexing into a field shape we do not understand.
    if len(valid_angle_of_view) < 28:
        return None
    base = order * 7
    fov = valid_angle_of_view[base + 1]
    if not 0 < fov <= 180:
        return None
    return float(fov)


def dewarp_fisheye(
    src: Image.Image,
    fisheye_fov_deg: float,
    output_fov_deg: float | None = None,
    out_size: tuple[int, int] | None = None,
) -> Image.Image | None:
    """Undistort one equidistant fisheye image to a rectilinear image.

    Model: equidistant fisheye  r_fish = f_fish * theta  (theta in radians).
    For a fisheye whose full field of view FOV_fish fills the frame's shorter
    side, the focal constant is  f_fish = (min(W,H)/2) / (FOV_fish/2 in
    radians). The rectilinear output uses  r_rect = f_rect * tan(theta), with
    f_rect = (out_W/2) / tan(FOV_out/2). We inverse-map each output pixel:
    from its rectilinear radius R, theta = atan(R/f_rect); if theta is within
    the fisheye's half-FOV, r_fish = f_fish*theta places the source pixel,
    otherwise the output pixel is black (beyond the captured field).

    The mapping is computed on a coarse grid and Pillow's C mesh transform
    interpolates between grid points (bilinear sampling), which stays within
    a fraction of a pixel of the exact mapping at a tiny share of the cost.

    Args:
        src: source PIL image (a full-frame fisheye segment). Converted to
            RGB if needed; not modified.
        fisheye_fov_deg: full field of view the fisheye captures (degrees).
        output_fov_deg: rectilinear output FOV; defaults to the fisheye FOV
            (use the whole captured field). Smaller zooms in, less corner
            stretch.
        out_size: (width, height) of the output; defaults to the source size.

    Returns: a PIL RGB image, or None on import/parameter failure so the
    caller can fall back to the raw fisheye.
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None

    w, h = src.size
    if not 0 < fisheye_fov_deg <= 180 or w == 0 or h == 0:
        return None
    out_w, out_h = out_size if out_size is not None else (w, h)
    out_fov = fisheye_fov_deg if output_fov_deg is None else output_fov_deg
    if not 0 < out_fov <= 180 or out_w <= 0 or out_h <= 0:
        return None
    if src.mode != "RGB":
        src = src.convert("RGB")

    fisheye_half = math.radians(fisheye_fov_deg) / 2.0
    # r = f_fish * theta; r_edge = min side/2 at theta = fisheye_half.
    f_fish = (min(w, h) / 2.0) / fisheye_half
    # rectilinear: r = f_rect * tan(theta).
    f_rect = (out_w / 2.0) / math.tan(math.radians(out_fov) / 2.0)

    def source_point(x: int, y: int) -> tuple[float, float]:
        dx, dy = x - out_w / 2.0, y - out_h / 2.0
        r = math.hypot(dx, dy)
        scale = f_fish * math.atan2(r, f_rect) / r if r else f_fish / f_rect
        return w / 2.0 + dx * scale, h / 2.0 + dy * scale

    xs = [*range(0, out_w, _MESH_STEP), out_w]
    ys = [*range(0, out_h, _MESH_STEP), out_h]
    points = {(x, y): source_point(x, y) for x in xs for y in ys}
    mesh = [
        (
            (x0, y0, x1, y1),
            # Pillow's quad corner order: NW, SW, SE, NE.
            (*points[x0, y0], *points[x0, y1], *points[x1, y1], *points[x1, y0]),
        )
        for x0, x1 in pairwise(xs)
        for y0, y1 in pairwise(ys)
    ]
    out = src.transform(
        (out_w, out_h), Image.Transform.MESH, mesh, Image.Resampling.BILINEAR
    )

    radius = f_rect * math.tan(fisheye_half)
    if radius < math.hypot(out_w, out_h) / 2.0:
        mask = Image.new("L", out.size, 0)
        cx, cy = (out_w - 1) / 2.0, (out_h - 1) / 2.0
        ImageDraw.Draw(mask).ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius), fill=255
        )
        out = Image.composite(out, Image.new("RGB", out.size), mask)
    return out


def to_jpeg_bytes(img: Image.Image) -> bytes:
    """Encode a PIL image as JPEG bytes (quality 100, 4:4:4)."""
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=100, subsampling=0)
    return buf.getvalue()


def crop_view(details: SVMDetails, view: str) -> Image.Image | None:
    """Crop one named view (front/rear/left/right/top) from the composite.

    Returns None when the view key is unknown or the data needed to crop is
    missing/malformed, so render_views can omit that view without failing.
    Raises ImportError with an install hint when Pillow is missing — serving
    any view at all is impossible without it, so that failure is loud.
    """
    try:
        from PIL import Image
    except ImportError as err:
        raise ImportError(
            f"SVM image support requires Pillow ({IMAGE_EXTRA_HINT})"
        ) from err
    match = next((v for v in VIEWS if v.key == view), None)
    if match is None:
        return None
    sizes = details.image_sizes
    if not details.image_bytes or not sizes or len(sizes) <= max(match.width_index, 1):
        return None
    height = sizes[1]
    width = sizes[match.width_index]
    if height <= 0 or width <= 0:
        return None
    # x offset = sum of preceding segment widths (in VIEWS order).
    x = 0
    for other in VIEWS[: VIEWS.index(match)]:
        if len(sizes) > other.width_index:
            x += sizes[other.width_index]
    try:
        img = Image.open(io.BytesIO(details.image_bytes))
        if x + width > img.width or height > img.height:
            return None
        cropped = img.crop((x, 0, x + width, height))
    except Exception:
        return None
    return cropped if cropped.mode == "RGB" else cropped.convert("RGB")


def render_views(details: SVMDetails, *, dewarp: bool = False) -> dict[str, bytes]:
    """Render all 5 SVM views as JPEG bytes keyed by view name.

    With ``dewarp=True`` the 4 camera segments are dewarped (FOV from
    ``details.valid_angle_of_view``, output FOV = clamp(fov * 0.78, 50, 85));
    TOP is never dewarped. Views that cannot be cropped are omitted — no
    exception for per-view failures. Raises ImportError with an install hint
    when Pillow is missing.
    """
    views: dict[str, bytes] = {}
    for order, view in enumerate(VIEWS):
        img = crop_view(details, view.key)
        if img is None:
            continue
        if dewarp and order < 4:
            fov = camera_fov_deg(details.valid_angle_of_view, order)
            if fov is not None:
                # Zoom in slightly so the output rectangle stays inside the
                # fisheye circle and the worst corner stretch is cropped
                # away. Factor tuned against a daylight capture: FRONT 76 ->
                # ~59, REAR 78 -> ~61, LEFT 87 -> ~68, RIGHT 81 -> ~63. Clamp
                # keeps the value sane if calibration reports an odd FOV.
                output_fov = max(50.0, min(fov * 0.78, 85.0))
                dewarped = dewarp_fisheye(img, fov, output_fov_deg=output_fov)
                if dewarped is not None:
                    img = dewarped
        views[view.key] = to_jpeg_bytes(img)
    return views
