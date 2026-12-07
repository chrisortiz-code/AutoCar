"""Deterministic search planner — decides where to look when the target is lost.

State machine:
  IDLE        — target is visible, no search needed
  ROTATE_BACK — rotate toward target's last-known position
  SWEEP       — 360-degree sweep at current location
  GOTO_FRONTIER — drive toward nearest unexplored frontier
  BACKTRACK   — return to target's last-known area

Each state outputs a motor command (forward, strafe, yaw) in [-1, 1].
No RL — purely rule-based.
"""

import math
import time

# Yaw speed for rotation maneuvers (fraction of max, [-1, 1])
ROTATE_SPEED = 0.5
DRIVE_SPEED = 0.3
BEARING_TOLERANCE = 0.15  # radians (~8.6 degrees) — close enough to face the target
SWEEP_RATE = 0.4  # yaw speed during sweep
SWEEP_TIMEOUT = 12.0  # seconds for a full 360 sweep
GOTO_TIMEOUT = 8.0  # max seconds driving toward a frontier
BACKTRACK_TIMEOUT = 10.0
REACQUIRE_BEARING_TOL = 0.3  # wider tolerance for frontier/backtrack headings


class SearchState:
    IDLE = "idle"
    ROTATE_BACK = "rotate_back"
    SWEEP = "sweep"
    GOTO_FRONTIER = "goto_frontier"
    BACKTRACK = "backtrack"
    DONE = "done"


class SearchPlanner:
    """Deterministic search behavior when target is lost."""

    def __init__(self):
        self._state = SearchState.IDLE
        self._state_start = 0.0
        self._sweep_start_theta = 0.0
        self._sweep_accumulated = 0.0
        self._frontier_bearing = 0.0
        self._frontier_dist = 0.0
        self._backtrack_x = 0.0
        self._backtrack_y = 0.0
        self._attempts = 0

    @property
    def state(self):
        return self._state

    @property
    def attempts(self):
        return self._attempts

    def on_target_found(self):
        """Call when the target is re-acquired."""
        self._state = SearchState.IDLE
        self._attempts = 0

    def on_target_lost(self):
        """Call when the target is first lost — begins search sequence."""
        if self._state == SearchState.IDLE:
            self._state = SearchState.ROTATE_BACK
            self._state_start = time.time()
            self._attempts += 1

    def step(self, local_map, robot_x_cm, robot_y_cm, robot_theta_rad):
        """Compute one step of search. Returns (forward, strafe, yaw) in [-1, 1],
        or None if in IDLE/DONE state (let RL handle it).

        Args:
            local_map: LocalMap instance with target memory and occupancy grid
            robot_x_cm, robot_y_cm: current robot position in world frame
            robot_theta_rad: current heading
        """
        if self._state == SearchState.IDLE:
            return None

        if self._state == SearchState.DONE:
            return None

        now = time.time()
        elapsed = now - self._state_start

        if self._state == SearchState.ROTATE_BACK:
            return self._step_rotate_back(
                local_map, robot_x_cm, robot_y_cm, robot_theta_rad, elapsed
            )

        if self._state == SearchState.SWEEP:
            return self._step_sweep(elapsed)

        if self._state == SearchState.GOTO_FRONTIER:
            return self._step_goto_frontier(
                local_map, robot_x_cm, robot_y_cm, robot_theta_rad, elapsed
            )

        if self._state == SearchState.BACKTRACK:
            return self._step_backtrack(
                robot_x_cm, robot_y_cm, robot_theta_rad, elapsed
            )

        return None

    def _step_rotate_back(self, local_map, rx, ry, rtheta, elapsed):
        """Rotate toward where the target was last seen."""
        result = local_map.bearing_to_target(rx, ry, rtheta)
        if result is None:
            # No target memory — go straight to sweep
            self._transition(SearchState.SWEEP)
            return (0.0, 0.0, SWEEP_RATE)

        bearing, dist = result

        if abs(bearing) < BEARING_TOLERANCE:
            # We're facing the last-known position — if it's close, sweep here;
            # if far, drive toward it briefly then sweep
            if dist < 50:  # within 50cm — sweep
                self._transition(SearchState.SWEEP)
                return (0.0, 0.0, SWEEP_RATE)
            else:
                # Drive toward it
                return (DRIVE_SPEED, 0.0, 0.0)

        if elapsed > 5.0:
            # Took too long to rotate — just sweep
            self._transition(SearchState.SWEEP)
            return (0.0, 0.0, SWEEP_RATE)

        # Rotate toward bearing
        yaw = ROTATE_SPEED if bearing > 0 else -ROTATE_SPEED
        return (0.0, 0.0, yaw)

    def _step_sweep(self, elapsed):
        """360-degree sweep in place."""
        if elapsed > SWEEP_TIMEOUT:
            # Sweep done without finding target — try frontiers
            self._transition(SearchState.GOTO_FRONTIER)
            return (0.0, 0.0, 0.0)

        return (0.0, 0.0, SWEEP_RATE)

    def _step_goto_frontier(self, local_map, rx, ry, rtheta, elapsed):
        """Drive toward the nearest unexplored frontier."""
        if elapsed > GOTO_TIMEOUT:
            # Spent enough time — try backtracking to last-known area
            if local_map.target.valid:
                self._backtrack_x = local_map.target.x_cm
                self._backtrack_y = local_map.target.y_cm
                self._transition(SearchState.BACKTRACK)
            else:
                # No target memory at all — sweep again
                self._transition(SearchState.SWEEP)
            return (0.0, 0.0, 0.0)

        frontiers = local_map.find_frontiers(rx, ry)
        if not frontiers:
            # No frontiers — fully explored area, backtrack
            if local_map.target.valid:
                self._backtrack_x = local_map.target.x_cm
                self._backtrack_y = local_map.target.y_cm
                self._transition(SearchState.BACKTRACK)
            else:
                self._transition(SearchState.SWEEP)
            return (0.0, 0.0, 0.0)

        # Pick nearest frontier
        bearing, dist = frontiers[0]
        rel_bearing = bearing - rtheta
        rel_bearing = (rel_bearing + math.pi) % (2 * math.pi) - math.pi

        if abs(rel_bearing) > REACQUIRE_BEARING_TOL:
            yaw = ROTATE_SPEED if rel_bearing > 0 else -ROTATE_SPEED
            return (0.0, 0.0, yaw)

        return (DRIVE_SPEED, 0.0, 0.0)

    def _step_backtrack(self, rx, ry, rtheta, elapsed):
        """Drive back toward the target's last-known position."""
        if elapsed > BACKTRACK_TIMEOUT:
            # Exhausted — restart search cycle
            self._transition(SearchState.ROTATE_BACK)
            self._attempts += 1
            return (0.0, 0.0, 0.0)

        dx = self._backtrack_x - rx
        dy = self._backtrack_y - ry
        dist = math.hypot(dx, dy)

        if dist < 30:  # within 30cm — arrived, sweep again
            self._transition(SearchState.SWEEP)
            return (0.0, 0.0, SWEEP_RATE)

        bearing = math.atan2(dy, dx)
        rel_bearing = bearing - rtheta
        rel_bearing = (rel_bearing + math.pi) % (2 * math.pi) - math.pi

        if abs(rel_bearing) > REACQUIRE_BEARING_TOL:
            yaw = ROTATE_SPEED if rel_bearing > 0 else -ROTATE_SPEED
            return (0.0, 0.0, yaw)

        return (DRIVE_SPEED, 0.0, 0.0)

    def _transition(self, new_state):
        self._state = new_state
        self._state_start = time.time()

    def reset(self):
        self._state = SearchState.IDLE
        self._attempts = 0
