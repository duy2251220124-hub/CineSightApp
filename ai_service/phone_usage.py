"""Find local light consistent with a screen near a mapped guest."""

import cv2
import numpy as np


def _surrounding_pixels(roi, component, head_width, head_height):
    kernel = np.ones((max(3, round(0.24 * head_height) | 1), max(3, round(0.25 * head_width) | 1)), dtype=np.uint8)
    return roi[(cv2.dilate(component, kernel) != 0) & (component == 0)]


def _has_compact_screen(gray, left, right, top, bottom):
    """Look below the head for a small, bright screen with a darker surround."""
    box_w, box_h = right - left, bottom - top
    roi = gray[bottom:bottom + round(0.62 * box_h), left:right]
    if not roi.size:
        return False
    lit = (roi >= 225).astype(np.uint8)
    min_area, max_area = 0.02 * box_w * box_h, 0.15 * box_w * box_h
    if np.count_nonzero(lit) < min_area:
        return False
    _, labels, regions, centers = cv2.connectedComponentsWithStats(lit)
    for label, ((_, _, w, h, area), (cx, cy)) in enumerate(zip(regions[1:], centers[1:]), 1):
        if not min_area <= area <= max_area or min(w, h) < 4 or max(w, h) > 2.5 * min(w, h):
            continue
        if area < 0.50 * w * h or not (0.12 * box_w <= cx <= 0.88 * box_w and cy <= 0.55 * box_h):
            continue
        component = (labels == label).astype(np.uint8)
        if np.mean(roi[component != 0] >= 245) < 0.55:
            continue
        ring = _surrounding_pixels(roi, component, box_w, box_h)
        if ring.size and np.median(ring) <= 140:
            return True
    return False


def _has_monochrome_glow(gray, left, right, top, mid, bottom):
    """Check for a saturated source or reflection against a darker local background."""
    box_w, box_h = right - left, bottom - top
    # A screen held below the face can illuminate both the face and the upper torso.
    roi = gray[mid:bottom + round(0.62 * box_h), left:right]
    saturated = (roi >= 245).astype(np.uint8)
    min_area, max_area = 0.028 * box_w * box_h, 0.58 * box_w * box_h
    if np.count_nonzero(saturated) < min_area:
        return False
    ambient = np.percentile(gray[top:mid, left:right], 85)
    if ambient > 200:
        return False

    _, labels, regions, centers = cv2.connectedComponentsWithStats(saturated)
    for label, ((_, _, region_w, region_h, area), (cx, cy)) in enumerate(zip(regions[1:], centers[1:]), 1):
        if not min_area <= area <= max_area or min(region_w, region_h) < 4:
            continue
        if area < 0.40 * region_w * region_h or region_h < 0.12 * box_h:
            continue
        if not (0.12 * box_w <= cx <= 0.88 * box_w and 0.56 * box_h <= mid - top + cy <= 1.50 * box_h):
            continue
        component = (labels == label).astype(np.uint8)
        core = roi[component != 0]
        clipped_fraction = np.mean(core >= 251)
        if clipped_fraction < 0.40:
            continue
        ring = _surrounding_pixels(roi, component, box_w, box_h)
        if not ring.size or np.mean(ring < 185) < 0.25:
            continue
        dark_surround = np.median(ring) <= 145
        reflected_glow = clipped_fraction >= 0.70 and (area >= 0.04 * box_w * box_h or dark_surround)
        compact_screen = dark_surround and area >= 0.75 * region_w * region_h and mid - top + cy >= box_h
        strong_contrast = (clipped_fraction >= 0.65 and area >= 0.16 * box_w * box_h
                           and ambient <= 160 and np.median(ring) <= 170)
        if reflected_glow or compact_screen or strong_contrast:
            return True
    return False


def find_suspected_phone_seats(raw_bgr, seat_boxes):
    """Look for local screen-like light around the head and upper torso of a mapped guest."""
    if not seat_boxes:
        return []

    gray = cv2.cvtColor(raw_bgr, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape
    scale_x = width / 1920.0
    scale_y = height / 1080.0
    suspected = []

    for seat, (x1, y1, x2, y2, _) in seat_boxes.items():
        left, right = round(x1 * scale_x), round(x2 * scale_x)
        top, bottom = round(y1 * scale_y), round(y2 * scale_y)
        box_w, box_h = right - left, bottom - top
        if min(box_w, box_h) < 14:
            continue

        mid = top + round(0.44 * box_h)
        forehead = gray[top:mid, left:right]
        roi_left = max(0, left - round(0.15 * box_w))
        roi_right = min(width, right + round(0.15 * box_w))
        roi_bottom = min(height, bottom + round(0.45 * box_h))
        roi_gray = gray[mid:roi_bottom, roi_left:roi_right]
        roi_color = raw_bgr[mid:roi_bottom, roi_left:roi_right]

        if (_has_monochrome_glow(gray, left, right, top, mid, bottom)
                or _has_compact_screen(gray, left, right, top, bottom)):
            suspected.append(seat)
            continue

        ambient = float(np.median(forehead))
        chroma = np.ptp(roi_color, axis=2)
        lit = (roi_gray >= max(182.0, ambient + 50.0)) & (chroma >= 12)
        if not lit.any():
            continue

        _, _, regions, centers = cv2.connectedComponentsWithStats(lit.astype(np.uint8))
        for (_, _, region_w, region_h, area), (cx, cy) in zip(regions[1:], centers[1:]):
            if not 0.025 * box_w * box_h <= area <= 0.35 * box_w * box_h:
                continue
            if min(region_w, region_h) < 4 or area < 0.44 * region_w * region_h:
                continue
            if max(region_w, region_h) > 3 * min(region_w, region_h):
                continue
            if not (left <= roi_left + cx <= right and top + 0.55 * box_h <= mid + cy <= bottom + 0.35 * box_h):
                continue
            suspected.append(seat)
            break

    return sorted(suspected)
