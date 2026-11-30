"""Conservative rereading of a missing division sign from visible ink."""

from dataclasses import dataclass
import re

import cv2
import numpy as np


_EQUATION = re.compile(r'^\s*(?:(?P<number>[0-9０-９]{1,2})[.．、)]\s*)?'
                       r'(?P<left>[0-9０-９]{2,12})\s*[=＝]\s*(?P<right>[0-9０-９]{1,12})\s*$')


@dataclass(frozen=True)
class _Mark:
    left: int
    top: int
    width: int
    height: int
    area: int

    @property
    def right(self):
        return self.left + self.width

    @property
    def x(self):
        return self.left + self.width / 2

    @property
    def y(self):
        return self.top + self.height / 2


def valid_division_reading(raw: str, reading: str) -> bool:
    match = _EQUATION.fullmatch(raw)
    if match is None or not isinstance(reading, str) or len(reading) != len(raw) + 1:
        return False
    return any(reading == raw[:index] + '÷' + raw[index:]
               for index in range(match.start('left') + 1, match.end('left')))


def _line_image(image, box):
    try:
        points = np.asarray(box, dtype=np.float32)
    except (ValueError, TypeError, OverflowError):
        return None
    if points.shape != (4, 2) or not np.isfinite(points).all():
        return None
    if (not cv2.isContourConvex(points) or np.any(points < 0)
            or np.any(points > np.asarray(image.shape[:2][::-1]) - 1)):
        return None
    if points[1, 0] <= points[0, 0] or points[3, 1] <= points[0, 1]:
        return None
    width = max(np.linalg.norm(points[1] - points[0]), np.linalg.norm(points[2] - points[3]))
    height = max(np.linalg.norm(points[3] - points[0]), np.linalg.norm(points[2] - points[1]))
    if height < 11 or not 2.5 <= width / height <= 31:
        return None
    target_width = round(64 * width / height)
    target = np.asarray([[0, 0], [target_width - 1, 0], [target_width - 1, 63], [0, 63]], dtype=np.float32)
    transform = cv2.getPerspectiveTransform(points, target)
    gray = cv2.warpPerspective(image, transform, (target_width, 64), borderValue=(255, 255, 255))
    return cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)


def _division_gap(image, prefix_count, left_count, right_count):
    _, mask = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    if not .012 <= np.count_nonzero(mask) / mask.size <= .38:
        return None
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    marks = [_Mark(*values) for values in stats[1:].tolist() if values[4] >= 4]
    if len(marks) > 65:
        return None
    digits = sorted((mark for mark in marks if mark.height >= 23 and
                     .06 * mark.height <= mark.width <= 1.08 * mark.height), key=lambda mark: mark.x)
    equal_gap = prefix_count + left_count
    if len(digits) != equal_gap + right_count:
        return None
    height = float(np.median([mark.height for mark in digits]))
    middle = float(np.median([mark.y for mark in digits]))
    if any(not .66 * height <= mark.height <= 1.4 * height or abs(mark.y - middle) > .25 * height
           for mark in digits):
        return None

    def in_gap(index):
        lower = digits[index - 1].right
        upper = digits[index].left
        return [mark for mark in marks if mark.left >= lower and mark.right <= upper and mark not in digits]

    def bar(mark):
        return (.26 * height <= mark.width <= .96 * height
                and mark.height <= .2 * height and mark.width >= 2.65 * mark.height)

    equals = sorted(in_gap(equal_gap), key=lambda mark: mark.y)
    if len(equals) != 2 or not all(map(bar, equals)):
        return None
    top, bottom = equals
    if not (.12 * height <= bottom.y - top.y <= .46 * height
            and abs(top.x - bottom.x) <= .12 * height
            and min(top.width, bottom.width) >= .7 * max(top.width, bottom.width)):
        return None

    def dot(mark):
        return (.045 * height <= min(mark.height, mark.width)
                and max(mark.height, mark.width) <= .28 * height
                and max(mark.height, mark.width) <= 2.15 * min(mark.height, mark.width)
                and mark.area >= .35 * mark.width * mark.height)

    candidates = []
    for index in range(prefix_count + 1, equal_gap):
        gap = sorted(in_gap(index), key=lambda mark: mark.y)
        if len(gap) != 3:
            continue
        top, center, bottom = gap
        if not (bar(center) and dot(top) and dot(bottom)):
            continue
        offsets = (center.y - top.y, bottom.y - center.y)
        if (all(.13 * height <= distance <= .45 * height for distance in offsets)
                and abs(offsets[0] - offsets[1]) <= .16 * height
                and max(abs(top.x - center.x), abs(bottom.x - center.x)) <= .12 * height
                and min(top.area, bottom.area) * 3 >= max(top.area, bottom.area)
                and abs(center.y - middle) <= .23 * height):
            candidates.append(index - prefix_count)
    return candidates[0] if len(candidates) == 1 else None


def reread_division_ink(image: np.ndarray, lines: list[dict], *, limit: int = 24) -> list[dict]:
    """Annotate supported readings without changing the engine's text or geometry."""
    result = []
    examined = 0
    for line in lines:
        raw = line.get('text')
        match = _EQUATION.fullmatch(raw) if isinstance(raw, str) else None
        if match is not None and examined < limit:
            examined += 1
            crop = _line_image(image, line.get('box'))
            if crop is not None:
                gap = _division_gap(crop, len(match.group('number') or ''), len(match.group('left')),
                                    len(match.group('right')))
                if gap is not None:
                    index = match.start('left') + gap
                    line = {**line, 'ink_reading': raw[:index] + '÷' + raw[index:]}
        result.append(line)
    return result
