"""Histogram-based target identification and re-acquisition.

Uses HSV histogram backprojection + CamShift for continuous tracking,
and full-frame backprojection scan for re-acquisition when the target
is lost. Much faster than sliding-window histogram comparison and more
robust than feature matching under lighting/viewpoint changes.

The key idea: build a histogram model of the target's color distribution,
then backproject it onto each frame to get a per-pixel probability map
of "this pixel looks like the target." CamShift finds the densest region.
"""

import cv2
import numpy as np

H_BINS = 32
S_BINS = 32
HIST_RANGE = [0, 180, 0, 256]
CHANNELS = [0, 1]

MIN_CONFIDENCE = 0.55
MIN_AREA_RATIO = 0.002
REACQUIRE_EXPAND = 2.0
TERM_CRITERIA = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 15, 1)


class TargetIdentifier:
    """Histogram backprojection tracker with re-acquisition."""

    def __init__(self):
        self._ref_hist = None
        self._track_window = None
        self._frame_area = 1
        self._ref_aspect = 1.0

    def set_reference(self, frame_bgr, x1, y1, x2, y2):
        """Initialize from a bounding box in a frame (pixel coords)."""
        roi = frame_bgr[y1:y2, x1:x2]
        if roi.size == 0:
            return

        hsv_roi = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)

        # Mask out very dark and very bright pixels (unreliable hue)
        mask = cv2.inRange(hsv_roi, np.array([0, 30, 30]),
                           np.array([180, 255, 245]))

        hist = cv2.calcHist([hsv_roi], CHANNELS, mask,
                            [H_BINS, S_BINS], HIST_RANGE)
        cv2.normalize(hist, hist, 0, 255, cv2.NORM_MINMAX)
        self._ref_hist = hist

        h, w = frame_bgr.shape[:2]
        self._frame_area = h * w
        self._ref_aspect = max(0.1, (x2 - x1) / max(1, y2 - y1))
        self._track_window = (x1, y1, x2 - x1, y2 - y1)

    def track(self, frame_bgr):
        """Track in the current frame. Returns (cx, cy, w, h, confidence) normalized
        or None if the target can't be found.

        Uses CamShift when we have a track window (fast, sub-ms),
        falls back to full-frame search when the window is lost.
        """
        if self._ref_hist is None:
            return None

        hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
        bp = cv2.calcBackProject([hsv], CHANNELS, self._ref_hist,
                                 HIST_RANGE, 1)

        # Morphology to clean up backprojection noise
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        bp = cv2.morphologyEx(bp, cv2.MORPH_OPEN, kernel)
        bp = cv2.morphologyEx(bp, cv2.MORPH_CLOSE, kernel)

        fh, fw = frame_bgr.shape[:2]

        if self._track_window is not None:
            tw = self._track_window
            # Clamp window to frame
            tx = max(0, min(tw[0], fw - 1))
            ty = max(0, min(tw[1], fh - 1))
            tw_w = max(1, min(tw[2], fw - tx))
            tw_h = max(1, min(tw[3], fh - ty))
            clamped = (tx, ty, tw_w, tw_h)

            try:
                ret, window = cv2.CamShift(bp, clamped, TERM_CRITERIA)
            except cv2.error:
                self._track_window = None
                return self._full_search(bp, fh, fw)

            (cx_px, cy_px), (rw, rh), angle = ret
            area = rw * rh

            if area < self._frame_area * MIN_AREA_RATIO:
                self._track_window = None
                return self._full_search(bp, fh, fw)

            # Confidence: mean backprojection intensity in the tracked region
            x, y, w, h = window
            if w > 0 and h > 0:
                roi_bp = bp[y:y + h, x:x + w]
                confidence = float(np.mean(roi_bp)) / 255.0
            else:
                confidence = 0.0

            if confidence < MIN_CONFIDENCE:
                self._track_window = None
                return self._full_search(bp, fh, fw)

            self._track_window = window
            return (cx_px / fw, cy_px / fh,
                    rw / fw, rh / fh, confidence)

        return self._full_search(bp, fh, fw)

    def _full_search(self, backprojection, fh, fw):
        """Scan the full backprojection map for the target — re-acquisition."""
        # Threshold to find candidate regions
        _, thresh = cv2.threshold(backprojection, 50, 255, cv2.THRESH_BINARY)

        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
        thresh = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, kernel)
        thresh = cv2.morphologyEx(thresh, cv2.MORPH_OPEN, kernel)

        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL,
                                       cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return None

        best_score = -1
        best_rect = None

        min_area = self._frame_area * MIN_AREA_RATIO
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area < min_area:
                continue

            x, y, w, h = cv2.boundingRect(cnt)
            roi_bp = backprojection[y:y + h, x:x + w]
            mean_bp = float(np.mean(roi_bp)) / 255.0

            # Score: combine backprojection intensity with area
            score = mean_bp * min(1.0, area / (self._frame_area * 0.01))

            if score > best_score:
                best_score = score
                best_rect = (x, y, w, h)

        if best_rect is None or best_score < MIN_CONFIDENCE:
            return None

        x, y, w, h = best_rect
        # Expand slightly for CamShift to converge better next frame
        ex = int(w * 0.15)
        ey = int(h * 0.15)
        self._track_window = (
            max(0, x - ex), max(0, y - ey),
            min(fw - max(0, x - ex), w + 2 * ex),
            min(fh - max(0, y - ey), h + 2 * ey),
        )

        cx = (x + w / 2) / fw
        cy = (y + h / 2) / fh
        return (cx, cy, w / fw, h / fh, best_score)

    def get_backprojection(self, frame_bgr):
        """Return the raw backprojection map (for debug visualization)."""
        if self._ref_hist is None:
            return None
        hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
        return cv2.calcBackProject([hsv], CHANNELS, self._ref_hist,
                                   HIST_RANGE, 1)

    def reset(self):
        self._ref_hist = None
        self._track_window = None
