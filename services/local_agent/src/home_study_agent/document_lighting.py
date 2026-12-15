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


def possible_hand_region_ratio(image: np.ndarray) -> float:
    height, width = image.shape[:2]
    ycrcb = cv2.cvtColor(image, cv2.COLOR_BGR2YCrCb)
    skin_mask = cv2.inRange(
        ycrcb,
        np.array((35, 133, 77), dtype=np.uint8),
        np.array((245, 180, 135), dtype=np.uint8),
    )
    kernel_size = max(3, round(min(height, width) * 0.008))
    if kernel_size % 2 == 0:
        kernel_size += 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel_size, kernel_size))
    skin_mask = cv2.morphologyEx(skin_mask, cv2.MORPH_OPEN, kernel)
    component_count, _, stats, _ = cv2.connectedComponentsWithStats(skin_mask, 8)
    image_area = float(height * width)
    largest_candidate = 0.0
    inner_left, inner_top = width * 0.08, height * 0.08
    inner_right, inner_bottom = width * 0.92, height * 0.92
    for index in range(1, component_count):
        x, y, component_width, component_height, area = stats[index]
        area_ratio = float(area) / image_area
        if area_ratio < 0.02 or area_ratio > 0.35:
            continue
        if x + component_width < inner_left or x > inner_right or y + component_height < inner_top or y > inner_bottom:
            continue
        fill_ratio = float(area) / max(1.0, float(component_width * component_height))
        if fill_ratio < 0.28:
            continue
        largest_candidate = max(largest_candidate, area_ratio)
    return largest_candidate


def _exterior_ink_centers(gray: np.ndarray, outside: np.ndarray) -> np.ndarray:
    """Possible isolated strokes outside the proposed page, in sample coordinates."""
    if not outside.any():
        return np.empty((0, 2), np.float64)
    smooth = cv2.medianBlur(gray, 3)
    noise = np.median(cv2.absdiff(gray, smooth)[outside])
    field = cv2.morphologyEx(smooth, cv2.MORPH_CLOSE, np.ones((13, 13), np.uint8))
    marks = outside & (cv2.subtract(field, smooth) >= max(6, 4 * noise + 2))
    _, _, parts, centers = cv2.connectedComponentsWithStats(marks.astype(np.uint8), 8)
    keep = ((parts[1:, cv2.CC_STAT_AREA] >= 8) & (parts[1:, cv2.CC_STAT_WIDTH] >= 3)
            & (parts[1:, cv2.CC_STAT_HEIGHT] >= 3))
    return centers[1:][keep]


def _fine_ink_centers(gray: np.ndarray, outside: np.ndarray, factors: np.ndarray) -> np.ndarray:
    # Looking at the average alone hides strokes thinner than the sampling cell.
    # Use a dark envelope to locate candidates, then verify ink at sensor scale.
    k = min(31, round(3 / min(factors)) | 1)
    pooled = cv2.erode(cv2.GaussianBlur(gray, (3, 3), 0), np.ones((k, k), np.uint8))
    sample = cv2.resize(pooled, outside.shape[::-1], interpolation=cv2.INTER_NEAREST)
    candidates = _exterior_ink_centers(sample, outside)
    confirmed = []
    # Keep the native-resolution work bounded on mottled desktops.
    for x, y in candidates[:32]:
        px, py = np.rint([x, y] / factors).astype(int)
        r = max(24, 4 * k)
        x0, y0 = max(0, px - r), max(0, py - r)
        patch = gray[y0:py+r+1, x0:px+r+1]
        smooth = cv2.GaussianBlur(patch, (3, 3), 0)
        noise = np.median(cv2.absdiff(patch, smooth))
        field = cv2.morphologyEx(smooth, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
        dark = cv2.subtract(field, smooth) >= max(7, 4 * noise + 2)
        # Nearby text inside the paper must never corroborate an exterior spot.
        xs = ((x0 + np.arange(patch.shape[1])) * factors[0]).astype(int)
        ys = ((y0 + np.arange(patch.shape[0])) * factors[1]).astype(int)
        dark &= outside[np.ix_(ys, xs)]
        _, _, stats, centers = cv2.connectedComponentsWithStats(dark.astype(np.uint8), 8)
        for (_, _, width, height, area), (cx, cy) in zip(stats[1:], centers[1:]):
            if max(width, height) >= 12 and area >= 15:
                confirmed.append(((x0 + cx) * factors[0], (y0 + cy) * factors[1]))
                break
    return np.array(confirmed)


def exterior_ink_lighting(gray: np.ndarray, corners: np.ndarray) -> PageLighting | None:
    """Check the actual crop independently of any global shadow threshold.

    A single minus sign or digit cannot establish a text row, but losing it
    can change the answer. Preserve the full frame when it is ambiguous.
    """
    scale = min(1.0, 960 / max(gray.shape))
    sample = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    factors = np.array(sample.shape[::-1]) / gray.shape[::-1]
    points = np.rint(corners.reshape(-1, 2) * factors).astype(np.int32)
    quad = cv2.fillConvexPoly(np.zeros_like(sample), points, 1)
    # Exclude the paper edge and its compression halo, as in the quality check.
    outside = cv2.dilate(quad, np.ones((7, 7), np.uint8)) == 0
    centers = _exterior_ink_centers(sample, outside)
    # A 1 px line can disappear in the median filter even at native scale.
    # One coarser mark elsewhere is no evidence that the fine ones survived.
    if len(centers) <= 8 and outside.any():
        fine = _fine_ink_centers(gray, outside, factors)
        if len(fine):
            if len(centers):
                distinct = np.linalg.norm(fine[:, None, :] - centers, axis=2).min(axis=1) > 5
                fine = fine[distinct]
            centers = np.concatenate((centers, fine))
    if not len(centers):
        return None
    field = cv2.morphologyEx(sample, cv2.MORPH_CLOSE, np.ones((17, 17), np.uint8))
    field = cv2.GaussianBlur(field, (0, 0), 3)
    if len(centers) <= 2:
        # A short isolated stroke can disappear at the ordinary 48-level
        # gain floor. Boost only its neighbourhood when substantial contrast
        # survives median filtering. Never amplify a clipped black exterior.
        contrast = cv2.subtract(field, cv2.medianBlur(sample, 3))
        floor = np.full_like(sample, 48)
        for x, y in np.minimum(np.rint(centers).astype(int), np.array(sample.shape[::-1]) - 1):
            roi = np.s_[max(0, y-12):y+13, max(0, x-12):x+13]
            if (20 <= field[y, x] < 48
                    and np.count_nonzero(outside[roi] & (contrast[roi] >= 14)) >= 12):
                cv2.circle(floor, (x, y), 34, 30, -1)
        if (floor < 48).any():
            floor = cv2.GaussianBlur(floor, (0, 0), 5)
            return PageLighting(np.maximum(field, floor), centers / factors, 30)
    return PageLighting(field, centers / factors)


def recover_boundary_contrast(gray: np.ndarray, recognition: np.ndarray, centers) -> None:
    """Refine only the recognition copy near a shadow crossing.

    Smoothing the full-page lighting map across a hard shadow can darken
    the paper right around a thin stroke. Estimate the two sides directly
    at sensor scale, with a soft transition back to the existing image.
    No dilation or erosion is applied to the recorded pen strokes.
    """
    radius = min(240, max(28, round(max(gray.shape) * .055)))
    size = min(71, max(17, radius // 4) | 1)
    kernel = np.ones((size, size), np.uint8)
    for x, y in np.rint(centers).astype(int):
        left, top = max(0, x - radius), max(0, y - radius)
        roi = np.s_[top:y + radius + 1, left:x + radius + 1]
        patch = gray[roi]
        field = cv2.morphologyEx(patch, cv2.MORPH_CLOSE, kernel)
        level = int(field[y - top, x - left])
        if not 20 <= level <= 145 or np.count_nonzero(field >= level + 50) < patch.size * .15:
            continue
        contrast = cv2.subtract(field, cv2.GaussianBlur(patch, (3, 3), 0))
        if np.count_nonzero((field <= level + 15) & (contrast >= 8)) < 9:
            continue
        dx = np.abs(np.arange(left, left + patch.shape[1], dtype=np.float32) - x)
        dy = np.abs(np.arange(top, top + patch.shape[0], dtype=np.float32) - y)
        weight = np.clip(2 - np.maximum(dx, dy[:, None]) * (2 / radius), 0, 1)
        local = cv2.divide(patch, np.maximum(field, 20), scale=222)
        if max(gray.shape) > 2 * 960:
            # Fine ink in a large JPEG can vanish when the OCR engine
            # resamples it. Boost existing contrast at the edges of strong
            # strokes. Do not fill in a gap or replace paper-coloured pixels.
            near_ink = cv2.dilate((local < 130).astype(np.uint8), np.ones((3, 3), np.uint8))
            mask = (near_ink > 0) & (local < 222) & (field >= 20) & (field <= level + 15)
            local[mask] = np.rint(222 * (local[mask].astype(np.float32) / 222) ** 3).astype(np.uint8)
        recognition[roi] = np.rint(recognition[roi] * (1 - weight) + local * weight).astype(np.uint8)


def dark_surround_evidence(gray: np.ndarray, page, background: np.ndarray, ink: np.ndarray,
                           stroke_groups, scale: float) -> dict:
    """Prove a dark surround on the uncorrected, bounded quality-analysis image.

    A dark half of a page can itself look like the desk. Require all four
    edges, bright paper on their inner sides, and no displaced stroke groups.
    This classifier only qualifies a frame-wide dark-pixel warning.
    """
    evidence = {'dark_surround_proven': False}
    if page is None or not .30 <= cv2.contourArea(page) / gray.size <= .68:
        return evidence
    corners = cv2.approxPolyDP(page, .012 * cv2.arcLength(page, True), True)
    if len(corners) != 4 or not cv2.isContourConvex(corners):
        return evidence
    points = corners.reshape(4, 2)
    height, width = gray.shape
    margin = max(6, round(min(gray.shape) * .012))
    if (np.min(points) < margin or np.max(points[:,0]) >= width-margin
            or np.max(points[:,1]) >= height-margin):
        return evidence
    # Do not trust a strip of illuminated paper along one side of the image.
    center = points.mean(axis=0) / [width,height]
    if np.max(np.abs(center - .5)) > .14:
        return evidence
    lengths = np.linalg.norm(points - np.roll(points, -1, axis=0), axis=1)
    if lengths.min() < .42 * lengths.max():
        return evidence
    quad = cv2.fillConvexPoly(np.zeros_like(gray), points, 1)
    inner = cv2.erode(quad, np.ones((7,7),np.uint8))
    outside = cv2.dilate(quad, np.ones((7,7),np.uint8)) == 0
    inside = inner > 0
    if not inside.any() or not outside.any():
        return evidence
    dark = gray < 50
    dark_share = np.count_nonzero(dark & outside) / max(1, np.count_nonzero(dark))
    page_dark = dark[inside].mean()
    evidence.update(page_dark_ratio=round(float(page_dark),4), dark_outside_share=round(dark_share,4))
    if dark_share < .92 or page_dark > .05 or dark[outside].mean() < .93:
        return evidence
    # A black rectangle printed on a larger pale page or a nested bright
    # patch in a shadow is not a reliable page boundary.
    if (gray[outside] >= 100).mean() > .003:
        return evidence
    for centers in stroke_groups:
        for point in centers:
            if cv2.pointPolygonTest(corners, tuple(map(float, point * scale)), True) < -margin:
                return evidence
    # The row detectors need several aligned glyphs. Even a short number
    # visible outside a bright quadrilateral can be work on a shadowed page.
    if len(_exterior_ink_centers(gray, outside)):
        return evidence
    # Letters can be dark. A continuous shadow band, missing corner, occluding
    # object or a dim side of the paper must remain reviewable. Use the
    # original pixels, never the CLAHE/compensated recognition view.
    low, high = np.percentile(background[inside], [1,90])
    if low < max(130, high * .68) or high < 165 or (background[inside] < high * .75).mean() > .22:
        return evidence
    dim = ((gray < max(95, high * .58)) & inside).astype(np.uint8)
    patches = cv2.morphologyEx(dim, cv2.MORPH_OPEN, np.ones((4,4), np.uint8))
    _, _, parts, _ = cv2.connectedComponentsWithStats(patches,8)
    if (patches.sum() > .03 * inner.sum()
            or np.any(parts[1:,cv2.CC_STAT_AREA] > .001 * inner.sum())
            or np.any(parts[1:,2:4] > .12 * lengths.min())):
        return evidence
    border = inside & (cv2.erode(inner,np.ones((11,11),np.uint8)) == 0)
    if (gray[border] < 110).mean() > .025:
        return evidence
    # A little white box, blank page or outline alone is insufficient.
    marks = (ink & inside & (cv2.subtract(background,gray) >= 24)).astype(np.uint8)
    y,x = np.where(marks)
    if len(x) < 160 or np.ptp(x) < width*.12 or np.ptp(y) < height*.06:
        return evidence
    _, _, parts, _ = cv2.connectedComponentsWithStats(marks,8)
    sizes = parts[1:,2:4]
    if np.count_nonzero((parts[1:,cv2.CC_STAT_AREA] >= 8) &
                        (sizes.max(axis=1) < .15 * lengths.min())) < 8:
        return evidence
    evidence['dark_surround_proven'] = True
    return evidence
