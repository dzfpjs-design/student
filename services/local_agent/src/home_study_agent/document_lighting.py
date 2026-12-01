"""Photometric correction of visible document ink in the original coordinate system."""
from __future__ import annotations

from typing import NamedTuple

import cv2
import numpy as np


class PageLighting(NamedTuple):
    background: np.ndarray
    ink_centers: np.ndarray
    gain_floor: int = 48


def _deep_shadow_rows(sample: np.ndarray, background: np.ndarray, *, dim_scene: bool = False) -> np.ndarray:
    """Look for actual rows of strokes beyond a bright-side page boundary."""
    empty = np.empty((0, 2), np.float64)
    low, high = (8, 45) if dim_scene else (12, 35)
    dark_paper = (background >= low) & (background < high)
    if np.count_nonzero(dark_paper) < sample.size * .05:
        return empty
    if not dim_scene and np.count_nonzero(background > 95) < sample.size * .10:
        return empty
    smooth = cv2.medianBlur(sample, 3)
    noise = np.median(cv2.absdiff(sample, smooth)[dark_paper])
    local_field = cv2.morphologyEx(smooth, cv2.MORPH_CLOSE, np.ones((13, 13), np.uint8))
    threshold = np.maximum(background * .24, max(5, 4 * noise + 3))
    ink = dark_paper & (cv2.subtract(local_field, smooth) >= threshold)
    if not ink.any() or np.count_nonzero(ink) > np.count_nonzero(dark_paper) * .22:
        return empty
    _, _, stats, centers = cv2.connectedComponentsWithStats(ink.astype('uint8'), 8)
    x, y, w, h, area = stats[1:].T
    glyphs = (area >= 4) & (w >= 2) & (h >= 2) & (w < sample.shape[1] * .10) & (h < sample.shape[0] * .10)
    if not 4 <= np.count_nonzero(glyphs) <= 8000:
        return empty
    marks = np.zeros(sample.shape, np.uint8)
    for left, top, width, height, _ in stats[1:][glyphs]:
        marks[top:top + height, left:left + width] = 1
    centers = centers[1:][glyphs]
    cx, cy = centers.astype(int).T
    aligned = np.zeros(len(centers), bool)
    # Work before camera orientation is known, including a portrait worksheet.
    for vertical in (False, True):
        kernel = np.ones((15, 3) if vertical else (3, 15), np.uint8)
        _, label, bands, _ = cv2.connectedComponentsWithStats(cv2.dilate(marks, kernel), 8)
        membership = label[cy, cx]
        counts = np.bincount(membership, minlength=len(bands))
        width, height = bands[:, cv2.CC_STAT_WIDTH], bands[:, cv2.CC_STAT_HEIGHT]
        along, across = (height, width) if vertical else (width, height)
        rows = (counts >= 4) & (along >= 3 * across)
        aligned |= rows[membership]
    return centers[aligned]


def estimate_page_lighting(gray: np.ndarray) -> PageLighting | None:
    """Estimate lighting only when recoverable dark-on-paper strokes are visible."""
    scale = min(1.0, 800 / max(gray.shape))
    sample = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    # A closing removes narrow letters from the estimated light field. Analyse
    # at bounded resolution, then apply the correction to full-resolution ink.
    background = cv2.morphologyEx(sample, cv2.MORPH_CLOSE, np.ones((17, 17), np.uint8))
    dim = (background >= 35) & (background <= 145)
    dim_scene = np.count_nonzero(background >= 64) < sample.size * .05
    deep_centers = _deep_shadow_rows(sample, background, dim_scene=dim_scene)
    gain_floor = 48
    if dim_scene and len(deep_centers):
        x, y = deep_centers.astype(int).T
        levels = background[y, x]
        near_black = levels[levels <= 16]
        paper_level = float(np.percentile(background, 95))
        # In a uniformly underexposed frame, or on the dark side of a dim
        # sheet, actual printed rows may occupy the lowest four sensor bits.
        # Require multiple aligned marks there before amplifying that range.
        if (len(near_black) >= max(8, .25 * len(levels)) and
                (paper_level <= 16 or paper_level >= 2 * np.median(near_black))):
            gain_floor = max(6, round(paper_level * .30))
        else:
            deep_centers = np.empty((0, 2), np.float64)
    if np.count_nonzero(dim) < sample.size * .05 and not len(deep_centers):
        return None
    strokes = (dim & (cv2.subtract(background, sample) >= 12)).astype(np.uint8)
    _, _, stats, centers = cv2.connectedComponentsWithStats(strokes, 8)
    parts = stats[1:]
    letters = ((parts[:, cv2.CC_STAT_AREA] >= 4) & (parts[:, cv2.CC_STAT_WIDTH] >= 2)
               & (parts[:, cv2.CC_STAT_HEIGHT] >= 3) & (parts[:, cv2.CC_STAT_HEIGHT] <= sample.shape[0] * .13)
               & (parts[:, cv2.CC_STAT_WIDTH] <= sample.shape[1] * .20))
    ink_centers = np.concatenate((centers[1:][letters], deep_centers))
    if len(ink_centers) < 3:
        return None
    # Points are in original camera coordinates so we can check whether a
    # bright rectangle chosen by the global threshold cuts off darker text.
    ink_centers *= [gray.shape[1] / sample.shape[1], gray.shape[0] / sample.shape[0]]
    return PageLighting(cv2.GaussianBlur(background, (0, 0), 3), ink_centers, gain_floor)


def compensate_lighting(gray: np.ndarray, lighting: PageLighting) -> np.ndarray:
    field = cv2.resize(lighting.background, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_LINEAR)
    # Bound gain in clipped blacks. Occlusion is still assessed on the unmodified image.
    return cv2.divide(gray, np.maximum(field, lighting.gain_floor), scale=222)
