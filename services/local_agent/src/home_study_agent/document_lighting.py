"""Photometric correction of visible document ink in the original coordinate system."""
from __future__ import annotations

from typing import NamedTuple

import cv2
import numpy as np


class PageLighting(NamedTuple):
    background: np.ndarray
    ink_centers: np.ndarray


def estimate_page_lighting(gray: np.ndarray) -> PageLighting | None:
    """Estimate lighting only when recoverable dark-on-paper strokes are visible."""
    scale = min(1.0, 800 / max(gray.shape))
    sample = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    # A closing removes narrow letters from the estimated light field. Analyse
    # at bounded resolution, then apply the correction to full-resolution ink.
    background = cv2.morphologyEx(sample, cv2.MORPH_CLOSE, np.ones((17, 17), np.uint8))
    dim = (background >= 35) & (background <= 145)
    if np.count_nonzero(dim) < sample.size * .05:
        return None
    strokes = (dim & (cv2.subtract(background, sample) >= 12)).astype(np.uint8)
    _, _, stats, centers = cv2.connectedComponentsWithStats(strokes, 8)
    parts = stats[1:]
    letters = ((parts[:, cv2.CC_STAT_AREA] >= 4) & (parts[:, cv2.CC_STAT_WIDTH] >= 2)
               & (parts[:, cv2.CC_STAT_HEIGHT] >= 3) & (parts[:, cv2.CC_STAT_HEIGHT] <= sample.shape[0] * .13)
               & (parts[:, cv2.CC_STAT_WIDTH] <= sample.shape[1] * .20))
    ink_centers = centers[1:][letters]
    if len(ink_centers) < 3:
        return None
    # Points are in original camera coordinates so we can check whether a
    # bright rectangle chosen by the global threshold cuts off darker text.
    ink_centers *= [gray.shape[1] / sample.shape[1], gray.shape[0] / sample.shape[0]]
    return PageLighting(cv2.GaussianBlur(background, (0, 0), 3), ink_centers)


def compensate_lighting(gray: np.ndarray, lighting: PageLighting) -> np.ndarray:
    field = cv2.resize(lighting.background, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_LINEAR)
    # Bound gain in clipped blacks. Occlusion is still assessed on the unmodified image.
    return cv2.divide(gray, np.maximum(field, 48), scale=222)
