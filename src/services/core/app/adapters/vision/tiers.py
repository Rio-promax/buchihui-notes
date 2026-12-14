"""Visual layout tiers for storyboard frames."""

from __future__ import annotations

from PIL import Image, ImageFilter

TIER_SIZES = {
    "small": (200, 115),
    "medium": (398, 224),
    "full": (798, 450),
}
DENSE_EDGE_DENSITY_THRESHOLD = 0.055


def measure_edge_density(image: Image.Image) -> float:
    """Estimate text and detail density from high-frequency grayscale edges."""

    edges = image.convert("L").filter(ImageFilter.FIND_EDGES)
    histogram = edges.histogram()
    edge_pixels = sum(histogram[32:])
    return edge_pixels / (image.width * image.height)


def classify_frame_tier(*, edge_density: float, key_page: bool) -> str:
    if key_page and edge_density >= DENSE_EDGE_DENSITY_THRESHOLD:
        return "full"
    if key_page:
        return "medium"
    return "small"
