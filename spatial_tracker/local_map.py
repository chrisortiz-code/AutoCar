"""Local map with target memory and frontier detection.

Wraps the existing OccupancyGrid from mapping.grid and adds:
- Target last-known position and bearing (in world frame)
- Explored/unexplored area queries
- Frontier detection (boundaries between explored and unknown)
- Dead-reckoning pose from motor commands
"""

import math
import time
import threading
import numpy as np

from mapping.grid import OccupancyGrid


class TargetMemory:
    """Tracks where and when the target was last seen in world coordinates."""

    def __init__(self):
        self.x_cm = 0.0
        self.y_cm = 0.0
        self.last_seen_time = 0.0
        self.valid = False
        self._history = []  # [(x, y, t)] last N positions for trajectory estimation
        self._max_history = 20

    def update(self, x_cm, y_cm, t=None):
        t = t or time.time()
        self.x_cm = x_cm
        self.y_cm = y_cm
        self.last_seen_time = t
        self.valid = True
        self._history.append((x_cm, y_cm, t))
        if len(self._history) > self._max_history:
            self._history.pop(0)

    def time_since_seen(self):
        if not self.valid:
            return float("inf")
        return time.time() - self.last_seen_time

    def estimated_velocity(self):
        """Estimate target velocity (cm/s) from recent history."""
        if len(self._history) < 2:
            return 0.0, 0.0
        x1, y1, t1 = self._history[-2]
        x2, y2, t2 = self._history[-1]
        dt = t2 - t1
        if dt < 0.01:
            return 0.0, 0.0
        return (x2 - x1) / dt, (y2 - y1) / dt

    def predicted_position(self):
        """Extrapolate target position based on last velocity."""
        if not self.valid:
            return None
        vx, vy = self.estimated_velocity()
        dt = self.time_since_seen()
        # Don't extrapolate too far — velocity estimate decays
        dt = min(dt, 3.0)
        return self.x_cm + vx * dt, self.y_cm + vy * dt

    def clear(self):
        self.valid = False
        self._history.clear()


class LocalMap:
    """Occupancy grid with target tracking and frontier detection."""

    def __init__(self, resolution_cm=5.0, size=400):
        self.grid = OccupancyGrid(resolution=resolution_cm, size=size)
        self.target = TargetMemory()
        self._lock = threading.Lock()

    def update_scan(self, robot_x_cm, robot_y_cm, robot_theta_rad, scan_points):
        with self._lock:
            self.grid.insert_scan(robot_x_cm, robot_y_cm, robot_theta_rad,
                                  scan_points)

    def update_target(self, robot_x_cm, robot_y_cm, robot_theta_rad,
                      bearing_rad, distance_cm):
        """Record target position from robot-relative observation."""
        tx = robot_x_cm + distance_cm * math.cos(robot_theta_rad + bearing_rad)
        ty = robot_y_cm + distance_cm * math.sin(robot_theta_rad + bearing_rad)
        with self._lock:
            self.target.update(tx, ty)

    def update_target_world(self, x_cm, y_cm):
        """Record target at known world coordinates."""
        with self._lock:
            self.target.update(x_cm, y_cm)

    def bearing_to_target(self, robot_x_cm, robot_y_cm, robot_theta_rad):
        """Return (relative_bearing_rad, distance_cm) to last-known target,
        or None if no target memory."""
        with self._lock:
            if not self.target.valid:
                return None
            pos = self.target.predicted_position()
            if pos is None:
                tx, ty = self.target.x_cm, self.target.y_cm
            else:
                tx, ty = pos

        dx = tx - robot_x_cm
        dy = ty - robot_y_cm
        dist = math.hypot(dx, dy)
        abs_bearing = math.atan2(dy, dx)
        rel_bearing = abs_bearing - robot_theta_rad
        # Normalize to [-pi, pi]
        rel_bearing = (rel_bearing + math.pi) % (2 * math.pi) - math.pi
        return rel_bearing, dist

    def is_path_clear(self, robot_x_cm, robot_y_cm, target_x_cm, target_y_cm):
        """Check if the straight-line path between two points is free of obstacles."""
        with self._lock:
            r0, c0 = self.grid.world_to_cell(robot_x_cm, robot_y_cm)
            r1, c1 = self.grid.world_to_cell(target_x_cm, target_y_cm)
            cells = OccupancyGrid._bresenham(r0, c0, r1, c1)
            prob = self.grid.probability_map()
            for r, c in cells:
                if not self.grid.in_bounds(r, c):
                    return False
                if prob[r, c] > 0.65:
                    return False
            return True

    def find_frontiers(self, robot_x_cm, robot_y_cm, max_range_cm=300):
        """Find frontier cells (free cells adjacent to unknown space).

        Returns list of (bearing_rad, distance_cm) relative to world origin,
        sorted by distance from robot. Frontiers are clustered by angle.
        """
        with self._lock:
            prob = self.grid.probability_map()
            free = prob < 0.4
            unknown = (prob > 0.45) & (prob < 0.55)

            # A frontier cell is free and adjacent to at least one unknown cell
            # Use morphological dilation of unknown to find boundaries
            kernel = np.ones((3, 3), dtype=np.uint8)
            unknown_u8 = unknown.astype(np.uint8)
            dilated = cv2.dilate(unknown_u8, kernel, iterations=1) if _has_cv2() else _dilate_simple(unknown_u8, kernel)
            frontier_mask = free & (dilated > 0)

            frontier_cells = np.argwhere(frontier_mask)
            if len(frontier_cells) == 0:
                return []

            robot_r, robot_c = self.grid.world_to_cell(robot_x_cm, robot_y_cm)
            results = []
            for r, c in frontier_cells:
                wx, wy = self.grid.cell_to_world(r, c)
                dx = wx - robot_x_cm
                dy = wy - robot_y_cm
                dist = math.hypot(dx, dy)
                if dist > max_range_cm:
                    continue
                bearing = math.atan2(dy, dx)
                results.append((bearing, dist))

            results.sort(key=lambda x: x[1])
            return _cluster_frontiers(results)

    def explored_ratio(self, robot_x_cm, robot_y_cm, radius_cm=200):
        """Fraction of cells within radius that are explored (not unknown)."""
        with self._lock:
            prob = self.grid.probability_map()
            r0, c0 = self.grid.world_to_cell(robot_x_cm, robot_y_cm)
            radius_cells = int(radius_cm / self.grid.resolution)

            r_min = max(0, r0 - radius_cells)
            r_max = min(self.grid.size, r0 + radius_cells)
            c_min = max(0, c0 - radius_cells)
            c_max = min(self.grid.size, c0 + radius_cells)

            region = prob[r_min:r_max, c_min:c_max]
            if region.size == 0:
                return 0.0

            unknown = ((region > 0.45) & (region < 0.55)).sum()
            return 1.0 - unknown / region.size


def _has_cv2():
    try:
        import cv2
        return True
    except ImportError:
        return False


def _dilate_simple(arr, kernel):
    """Fallback dilation without cv2."""
    from scipy.ndimage import binary_dilation
    return binary_dilation(arr, structure=kernel).astype(np.uint8)


def _cluster_frontiers(frontiers, angle_threshold=0.3):
    """Cluster nearby frontiers by angle, return centroids."""
    if not frontiers:
        return []

    clusters = []
    current = [frontiers[0]]

    for bearing, dist in frontiers[1:]:
        if abs(bearing - current[-1][0]) < angle_threshold:
            current.append((bearing, dist))
        else:
            avg_b = sum(b for b, _ in current) / len(current)
            avg_d = sum(d for _, d in current) / len(current)
            clusters.append((avg_b, avg_d))
            current = [(bearing, dist)]

    if current:
        avg_b = sum(b for b, _ in current) / len(current)
        avg_d = sum(d for _, d in current) / len(current)
        clusters.append((avg_b, avg_d))

    return clusters
