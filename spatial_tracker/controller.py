"""Top-level controller — orchestrates target ID, local map, and search planner.

This is the main interface that the RL tracking loop (rl_track.py) calls.
When the target is visible, it returns None (let RL drive). When the target
is lost, it runs the deterministic search planner and returns motor commands.

Usage:
    ctrl = SpatialController()
    ctrl.set_reference(frame, x1, y1, x2, y2)

    # Each frame:
    result = ctrl.update(frame, depth_frame, lidar_scan, robot_pose)
    if result is not None:
        forward, strafe, yaw = result  # deterministic search commands
    else:
        # target visible — let RL policy drive
        pass
"""

import math
import time
import threading

from .target_id import TargetIdentifier
from .local_map import LocalMap
from .search_planner import SearchPlanner, SearchState


LOST_TRANSITION_DELAY = 0.5  # seconds before switching from RL to search
TARGET_DEPTH_DEFAULT_CM = 100  # assumed depth when no depth sensor


class SpatialController:
    """Coordinates target identification, mapping, and search."""

    def __init__(self, grid_resolution_cm=5.0, grid_size=400):
        self.target_id = TargetIdentifier()
        self.local_map = LocalMap(resolution_cm=grid_resolution_cm, size=grid_size)
        self.planner = SearchPlanner()

        self._active = False
        self._last_seen_time = 0.0
        self._searching = False
        self._lock = threading.Lock()

        # Odometry state (updated from motor commands)
        self._robot_x = 0.0
        self._robot_y = 0.0
        self._robot_theta = 0.0

    def set_reference(self, frame_bgr, x1, y1, x2, y2):
        """Initialize target from bounding box."""
        self.target_id.set_reference(frame_bgr, x1, y1, x2, y2)
        self._active = True
        self._searching = False
        self.planner.reset()

    def update_pose(self, x_cm, y_cm, theta_rad):
        """Update robot pose from odometry or external source."""
        self._robot_x = x_cm
        self._robot_y = y_cm
        self._robot_theta = theta_rad

    def update_pose_from_command(self, forward, strafe, yaw, dt):
        """Dead-reckoning pose update from motor commands.

        Approximate: integrates velocity commands over dt.
        forward/strafe in motor-speed units, yaw in rad/s, dt in seconds.
        """
        # Convert motor commands to approximate displacement
        # These scale factors should be tuned to your robot's actual speeds
        CM_PER_UNIT = 15.0  # cm/s per unit of forward/strafe command
        RAD_PER_UNIT = 0.8  # rad/s per unit of yaw command

        v_fwd = forward * CM_PER_UNIT
        v_lat = strafe * CM_PER_UNIT
        omega = yaw * RAD_PER_UNIT

        mid_theta = self._robot_theta + omega * dt / 2
        self._robot_x += (v_fwd * math.cos(mid_theta) - v_lat * math.sin(mid_theta)) * dt
        self._robot_y += (v_fwd * math.sin(mid_theta) + v_lat * math.cos(mid_theta)) * dt
        self._robot_theta += omega * dt

    def update(self, frame_bgr, depth_frame=None, scan_points=None):
        """Process one frame. Returns (forward, strafe, yaw) if searching,
        or None if the target is visible (RL should drive).

        Also returns tracking info as a second value:
            (commands_or_none, info_dict)
        """
        if not self._active:
            return None, {"state": "inactive"}

        rx, ry, rtheta = self._robot_x, self._robot_y, self._robot_theta

        # Update occupancy grid from lidar
        if scan_points:
            self.local_map.update_scan(rx, ry, rtheta, scan_points)

        # Run histogram tracker
        track_result = self.target_id.track(frame_bgr)

        now = time.time()

        if track_result is not None:
            cx, cy, w, h, confidence = track_result
            self._last_seen_time = now

            # Estimate target position in world frame
            bearing_rad = (cx - 0.5) * math.radians(87)  # ~87° RealSense HFOV
            if depth_frame is not None:
                fh, fw = depth_frame.shape[:2]
                px = int(cx * fw)
                py = int(cy * fh)
                r = max(1, int(min(w, h) * min(fw, fh) * 0.1))
                roi = depth_frame[
                    max(0, py - r):min(fh, py + r),
                    max(0, px - r):min(fw, px + r),
                ]
                valid = roi[roi > 0]
                depth_cm = float(valid.mean()) / 10.0 if len(valid) > 0 else TARGET_DEPTH_DEFAULT_CM
            else:
                depth_cm = TARGET_DEPTH_DEFAULT_CM

            self.local_map.update_target(rx, ry, rtheta, bearing_rad, depth_cm)

            if self._searching:
                self._searching = False
                self.planner.on_target_found()

            return None, {
                "state": "tracking",
                "cx": cx, "cy": cy, "w": w, "h": h,
                "confidence": confidence,
                "target_depth_cm": depth_cm,
                "search_attempts": self.planner.attempts,
            }

        # Target not visible
        time_lost = now - self._last_seen_time

        if time_lost < LOST_TRANSITION_DELAY:
            # Brief loss — let RL coast
            return None, {
                "state": "coasting",
                "time_lost": time_lost,
                "search_attempts": self.planner.attempts,
            }

        # Lost long enough — engage search
        if not self._searching:
            self._searching = True
            self.planner.on_target_lost()

        commands = self.planner.step(self.local_map, rx, ry, rtheta)

        if commands is None:
            commands = (0.0, 0.0, 0.0)

        return commands, {
            "state": "searching",
            "search_phase": self.planner.state,
            "time_lost": time_lost,
            "search_attempts": self.planner.attempts,
            "target_memory_valid": self.local_map.target.valid,
            "target_time_since_seen": self.local_map.target.time_since_seen(),
        }

    def reset(self):
        """Full reset — clear target, map, and search state."""
        self.target_id.reset()
        self.planner.reset()
        self.local_map.target.clear()
        self._active = False
        self._searching = False
        self._robot_x = 0.0
        self._robot_y = 0.0
        self._robot_theta = 0.0

    @property
    def is_searching(self):
        return self._searching

    @property
    def search_state(self):
        return self.planner.state
