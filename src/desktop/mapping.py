"""Screenshot pixels <-> display points.

The planner sees one downscaled screenshot (shot_w x shot_h pixels). AX
geometry and CGEvent both use Quartz global points on the main display.
This module is the single conversion point: pure math here, Quartz display
bounds fetched lazily so the module imports on headless machines.
"""

from __future__ import annotations


def display_bounds() -> tuple[float, float, float, float] | None:
    """(x, y, width, height) of the main display in points, or None."""
    try:
        from Quartz import CGDisplayBounds, CGMainDisplayID
        b = CGDisplayBounds(CGMainDisplayID())
        return (float(b.origin.x), float(b.origin.y),
                float(b.size.width), float(b.size.height))
    except Exception:  # noqa: BLE001 — no Quartz / headless
        return None


def shot_to_points(x: float, y: float, shot_w: int, shot_h: int,
                   bounds: tuple[float, float, float, float]
                   ) -> tuple[float, float] | None:
    """Screenshot pixel -> global display point, or None off the display.

    Pixel centers map like freefall's act/mapping.py: (x + 0.5) scaled by
    display-pt-per-shot-px, offset by the display origin (which can be
    negative on multi-monitor setups).
    """
    bx, by, bw, bh = bounds
    if shot_w <= 0 or shot_h <= 0 or bw <= 0 or bh <= 0:
        return None
    gx = bx + (float(x) + 0.5) * bw / shot_w
    gy = by + (float(y) + 0.5) * bh / shot_h
    if not (bx <= gx < bx + bw and by <= gy < by + bh):
        return None
    return round(gx, 1), round(gy, 1)


def points_to_shot(x: float, y: float, w: float, h: float,
                   shot_w: int, shot_h: int,
                   bounds: tuple[float, float, float, float]
                   ) -> tuple[float, float, float, float]:
    """AX rect in points -> rect in screenshot pixels (for the prompt)."""
    bx, by, bw, bh = bounds
    sx = (float(x) - bx) * shot_w / bw
    sy = (float(y) - by) * shot_h / bh
    sw = float(w) * shot_w / bw
    sh = float(h) * shot_h / bh
    return sx, sy, sw, sh
