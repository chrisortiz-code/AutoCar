# AutoCar

Software stack for a mecanum-wheel mobile robot built around an NVIDIA Jetson: low-level ODrive motor control, an RPLIDAR S2 + Intel RealSense sensor pipeline, classical and learned perception, a unified FastAPI control server, an Android operator app, and on-robot inference for a reinforcement-learning target-following policy trained in NVIDIA Isaac Lab.

**Project site (photos, data sheet, app screenshots): https://ortiz-autocar.netlify.app/**

> **Authorship.** I (Chris Ortiz) wrote the software in this repository. I did not design or model the robot's chassis or hardware; I helped with assembly and wiring.

---

## Contents

- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [Components](#components)
- [RL policy deployment](#rl-policy-deployment)
- [Hardware](#hardware)
- [Setup and running](#setup-and-running)
- [Configuration](#configuration)
- [UDP motor protocol](#udp-motor-protocol)
- [HTTP API overview](#http-api-overview)
- [Key parameters](#key-parameters)
- [Status and limitations](#status-and-limitations)

---

## Architecture

All motion commands, regardless of source, end up as small UDP packets sent to a single motor daemon (`robot/universal_receiver.py`). That daemon owns the ODrives and applies a LiDAR safety filter, a health monitor, and a watchdog before any command reaches the wheels.

```
 Clients                       Unified API server (python -m api, :8080)                 Motor daemon (Jetson)
┌────────────────────┐        ┌───────────────────────────────────────────────┐        ┌──────────────────────────────┐
│ Android app        │  HTTP  │ FastAPI routers                               │        │ robot/universal_receiver.py  │
│ (Kotlin / Compose) │──/WS──►│  drive · paths · sensors · safety             │  UDP   │   watchdog (0.5 s)           │
│ Browser viewers    │        │  face · track · color · obstacles · rl        │──:5555►│   SafetyFilter (LiDAR)       │
└────────────────────┘        │  viewers (HTML dashboards)                    │        │   HealthMonitor (temp/vbus)  │
                              │                                               │◄─:5556─│   status responder ('?')     │
 Standalone senders           │ Shared sensor readers                         │  JSON  │            │                 │
┌────────────────────┐        │  CameraReader  (RealSense RGB + depth)        │        │            ▼                 │
│ ps4_sender.py      │──UDP──►│  LidarProxy ──► lidar.viewer subprocess :8092 │        │  ODrive transport            │
│ face_follow / cam  │        │                                               │        │  USB | odrive-CAN | raw CAN  │
│ controllers        │        │ rl_policy.PolicyRunner (PyTorch / TorchScript)│        │            │                 │
└────────────────────┘        └───────────────────────────────────────────────┘        │      4x ODrive + motors      │
                                                                                        └──────────────────────────────┘
```

The safety filter in the receiver polls the LiDAR viewer's `/scan` endpoint at `127.0.0.1:8092`, so it is effective when the API server (which spawns the LiDAR viewer) runs on the same Jetson as the receiver.

## Repository layout

```
api/                  Unified FastAPI server (python -m api)
  routers/            drive, paths, sensors, safety, face, object_track, color_track,
                      obstacles, rl_track, viewers
  udp.py              Shared UDP sender + mecanum kinematics, timed moves
  auth.py             Optional bearer-token auth
android/              Android operator app (Kotlin, Jetpack Compose)
robot/                Motor daemon and ODrive interfaces
  universal_receiver.py   UDP -> ODrive daemon (transport auto-detect)
  motor_control.py        ODrive Python library interface (USB or SocketCAN)
  can_bus.py              Legacy raw python-can ODrive interface
  identify_motors.py      Map ODrive serial numbers to wheel positions
  safety_filter.py        LiDAR repulsive-field safety filter
  health_monitor.py       Jetson thermals, bus voltage, OOM priority
  odrive_stress_test.py   Single-ODrive stress test
  constants.py            Wheel / gearing constants
camera/               RealSense D435 reader (RGB + depth, demo mode)
lidar/                RPLIDAR S2 reader, viewer, subprocess proxy, baud negotiation
face_detection/       Pluggable face detectors + benchmark
object_tracking/      Pluggable reference-image trackers + benchmark
rl_policy/            Standalone actor network, inference runner, export, test tools
  checkpoints/        Trained actor checkpoints (raw and TorchScript FP16)
controllers/          Standalone controllers (PS4, colour tracking, face follow)
lib/path_db.py        Path storage (JSON) with FFT compression
gui/                  HTML front-ends served by the API viewers
models/               Cache directory for downloaded detector weights
```

## Components

### Motor control (`robot/`)

- **`universal_receiver.py`** listens on UDP `:5555` and drives four ODrives. `--transport auto` (default) chooses between:
  - `odrive-can`: the ODrive Python library over a SocketCAN interface (gs_usb adapter),
  - `can`: the legacy raw `python-can` implementation in `can_bus.py`,
  - `usb`: the ODrive Python library over USB, one ODrive per wheel (`motor_control.MecanumUSB`).
- **`identify_motors.py`** discovers the USB ODrives, spins each one in turn, and saves a serial-number-to-wheel mapping to `robot/motor_config.json`, which `MecanumUSB.connect()` uses afterwards.
- Mecanum mixing is done on the receiver for `D` packets. A `--diff-drive` mode drives only two wheels.
- **Protection layers** on the receiver:
  - Watchdog: no packet for 0.5 s sets zero velocity; 10 s idle disarms the motors.
  - Current-spike detection: a motor drawing more than 20 A above the mean of the others (and over 5 A) triggers e-stop and recovery.
  - Automatic fault recovery (stop, clear errors, re-arm) on ODrive faults.
  - `SafetyFilter`: a repulsive vector field from LiDAR points within a forward field of view. Commands are slowed and deflected between the slow and minimum distances, or blocked. Defaults: 250 mm minimum, 800 mm slow, ±60° FOV; configurable at runtime.
  - `HealthMonitor`: reads Jetson thermal zones and ODrive bus voltage. Speed is scaled to 50 % on warning and to 0 on critical thresholds. The receiver also lowers its own OOM-killer priority.

### Unified API server (`api/`)

One FastAPI app (default port 8080, OpenAPI docs at `/docs`) replaces the separate Flask servers used in earlier versions. It shares one camera reader and one LiDAR reader across all routers and talks to the motor daemon only through the UDP protocol below. Run it with `--demo` to use synthetic camera and LiDAR data without hardware.

| Router | Prefix | Purpose |
|---|---|---|
| drive | `/api/drive` | Polar moves, combined translate+rotate moves, per-wheel and velocity commands, stop / e-stop, motor status |
| paths | `/api/paths`, `/api/record/*` | Path CRUD, preview, execution, continuous recording of driven commands |
| sensors | `/api/sensors/*`, `/api/ws/sensors` | Status, LiDAR scan, RGB/depth MJPEG, depth point samples, WebSocket sensor push |
| safety | `/api/safety` | Enable/disable and configure the receiver's safety filter, health status |
| face | `/api/face` | Face tracking / following with a selectable detector backend |
| track | `/api/track` | Drag-to-select object tracking / following (reference-image matcher) |
| color | `/api/color` | Click-to-pick HSV colour tracking with optional depth-based range control |
| obstacles | `/api/obstacles` | YOLO obstacle detection with annotated MJPEG stream |
| rl | `/api/rl` | RL policy tracking: start/stop, set target, checkpoint list, RGB and depth streams |
| viewers | `/viewer/*` | Browser dashboards: `dashboard`, `lidar`, `camera`, `obstacles`, `drive`, `paths`, `rl` |

Control endpoints use optional bearer-token authentication (`API_TOKEN`); MJPEG streams are unauthenticated.

### Android app (`android/`)

Kotlin / Jetpack Compose client for the API (Retrofit + OkHttp, kotlinx.serialization, DataStore; minSdk 26, targetSdk 36).

- Tabs: Sensors, Face, Track, RL, Color, Config, Drive, Paths; a two-rail layout for tablets in landscape.
- Live MJPEG views, a LiDAR polar plot fed by the `/api/ws/sensors` WebSocket, and tap or drag target selection on the video.
- Gamepad input through Android's input APIs, for driving and navigating the UI.
- An SSH terminal viewport (sshj) for running commands on the robot from the app.
- Configurable host, port (default 8080), and bearer token.

### Sensors (`camera/`, `lidar/`)

- **`camera/reader.py`** streams RGB and aligned depth from an Intel RealSense D435, fills depth holes, and provides a synthetic demo mode.
- **`lidar/reader.py`** reads an RPLIDAR S2 (1 Mbps over a USB serial adapter, or the Jetson UART), with patches for `pyrplidar` dense-capsule parsing. Scan modes: Standard, DenseBoost, UltraDense.
- **`lidar/viewer.py`** serves a polar-plot web UI and a `/scan` JSON endpoint on `:8092`. **`lidar/proxy.py`** runs the viewer as a subprocess and polls it, which keeps LiDAR parsing out of the API process.
- **`lidar/negotiate_baud.py`** switches the S2 to a lower baud rate (for example 256000) for more reliable use on the Jetson GPIO UART.

### Face detection (`face_detection/`)

A common `FaceDetector` interface with four backends selected by name: **MediaPipe**, **YuNet** (OpenCV Zoo ONNX), **YOLO** (Ultralytics; `.pt`, `.onnx`, or TensorRT `.engine`), and **SCRFD** (InsightFace). `face_detection/bench.py` compares backends on a live feed and reports latency statistics. `controllers/face_follow_controller.py` provides "trace" (rotate to keep a face centred) and "follow" (also hold distance) modes.

### Object tracking (`object_tracking/`)

Reference-image matchers behind one `ObjectMatcher` interface (`set_reference_roi`, `find`):

| Backend | Method |
|---|---|
| `sift` | SIFT features + FLANN matching (default for `/api/track` and `/api/rl`) |
| `histogram` | Multi-scale HSV-histogram sliding window |
| `nanotrack` | OpenCV NanoTrack (ONNX models required) |
| `mixformer` | MixFormerV2 via ONNX Runtime (model not included) |
| `litetrack` | LiteTrack via ONNX Runtime (models not included) |

By default every backend is wrapped with a colour-blob fallback that samples the reference crop's HSV colour and finds the largest matching blob when the primary backend loses the target. `object_tracking/bench.py` benchmarks backends on a live feed.

### Obstacle detection (`api/routers/obstacles.py`)

Runs Ultralytics YOLO on the shared camera frames in a background thread. The default is `yolo11s` (a TensorRT `.engine` if present, otherwise `.pt`). Passing a class list switches to a YOLO-World open-vocabulary model. Confidence, image size, and model are set per request.

### Paths (`lib/path_db.py`, `api/routers/paths.py`)

Paths are stored as sequences of steps or as continuous recordings of driven commands. Continuous recordings are compressed with a sparse real FFT. A UDP relay (`PATH_RELAY_PORT`, default 5557) forwards controller packets to the receiver and captures them while recording. Playback uses timed, ramped wheel-velocity moves at 50 Hz with heading compensation for combined translate+rotate segments.

## RL policy deployment

`rl_policy/` contains **inference only**. The policy was trained separately (private repository) in NVIDIA Isaac Lab, using a custom target-following environment with PPO and an asymmetric actor-critic. This repository loads the exported actor and runs it on the robot.

**Network (`rl_policy/model.py`).** A pure-PyTorch re-implementation of the trained actor that reads its architecture from checkpoint weights:

- a 2D CNN encoder over a 64×64 depth image (1 channel) or RGB-D image (4 channels), with an optional linear compressor;
- an optional 1D-CNN LiDAR encoder over a fixed-size range vector, with an optional projection;
- a low-dimensional target state vector;
- an LSTM over the concatenated features, followed by an MLP action head that outputs body-frame `[forward, strafe, yaw]` (or `[forward, yaw]` for 2-action variants).

Supported state layouts are 3-D, 4-D, and 6-D, and 6-D plus 8/12/16/24/32 LiDAR sector minima. All are built from target bearing, target depth, box size, a target-known flag, and desired follow distance.

**Runtime (`rl_policy/inference.py`, `api/routers/rl_track.py`).**

1. The operator drag-selects the target on the camera stream (web viewer or Android app).
2. A reference-image tracker (SIFT by default, with the colour-blob fallback) locates the target every frame.
3. At 15 Hz, `PolicyRunner` builds the image tensor from the RealSense frame, samples target depth from the depth image inside the tracked box, bins the RPLIDAR scan into angular slots (shifted to match the simulator's −180°..180° convention), and steps the LSTM.
4. A reactive LiDAR repulsion term is blended into the actions (danger zone 400 mm, critical 200 mm). Actions are converted to a `D` packet and sent to the receiver.
5. If the target is lost, the robot coasts for 0.5 s, then stops; the LSTM state resets after 2 s. If a LiDAR-equipped model has no LiDAR data, motor output is zeroed.

**Sim-to-real bridge.** In simulation the target is encoded as a green object. On hardware the tracked bounding box is painted green in the RL stream (semi-transparent overlay), so the operator sees the target as the policy was trained to see it. Tracker-derived quantities (bearing, box size, depth at the box) reach the policy through the state vector.

**Deployment tooling.**

- `export_jetson.py` exports checkpoints to TorchScript FP16. `PolicyRunner` prefers the `*_traced_fp16.pt` file when present and caps GPU memory at 40 % of the device.
- `benchmark.py` measures forward-pass and preprocessing latency on the current device, and compares available OpenCV trackers.
- `sim_test.py` is a headless 2D simulator for checking policy behaviour. It can optionally send real `D` packets so the wheels can be checked with the robot on a stand.
- `debug_policy.py` prints raw actions for every checkpoint on a fixed synthetic scenario.

Checkpoints included: `depthonly_curriculum` (default, v1 and v2 TorchScript), `depth_compbottleneck`, `rgbd_trace`, `rgbd_find`.

## Hardware

The robot hardware was designed by others; this list describes what the software targets.

| Component | Details |
|---|---|
| Compute | NVIDIA Jetson (backend notes reference Jetson Orin Nano) |
| Drive | 4 × mecanum wheels, 16:90 gearing, 9.55 cm effective wheel diameter |
| Motor controllers | 4 × ODrive (one motor per controller; `odrive_stress_test.py` targets ODrive S1, FW 0.6.x) over USB or CAN |
| CAN adapter (optional) | USB gs_usb (SocketCAN) or slcan serial adapter |
| LiDAR | Slamtec RPLIDAR S2 (USB serial adapter or Jetson UART) |
| Depth camera | Intel RealSense D435 (a plain V4L2 webcam works for some modes) |
| Operator input | Android phone or tablet, PS4 / Android-compatible gamepad, browser |

## Setup and running

```bash
pip install -r requirements.txt
cp .env.example .env            # then set ROBOT_IP etc.
```

`requirements.txt` covers the core stack. Some features need extra packages: `ultralytics` (YOLO obstacle and face detection), `insightface` + `onnxruntime` (SCRFD), `onnxruntime` (MixFormer / LiteTrack), and `python-can` (raw CAN transport). Tracker and detector model files are not committed (see `.gitignore` and the backend docstrings).

**1. First time only: map ODrives to wheels (USB transport)**

```bash
python robot/identify_motors.py
```

**2. Motor daemon (on the Jetson)**

```bash
python robot/universal_receiver.py                      # auto-detect transport
python robot/universal_receiver.py --transport usb      # or odrive-can | can
python robot/universal_receiver.py --diff-drive --no-safety \
       --safety-min-dist 250 --safety-slow-dist 800
```

**3. API server (on the Jetson, or anywhere for demo mode)**

```bash
python -m api                          # camera + LiDAR + all routers on :8080
python -m api --demo                   # synthetic sensors, no hardware needed
python -m api --no-camera --no-lidar   # motors only
python -m api --scan-mode 1 --cam-width 848 --cam-height 480 --cam-fps 30
```

Then open `http://<robot-ip>:8080/docs` for the API or `http://<robot-ip>:8080/viewer/dashboard` for the browser dashboard.

**4. Android app**

Open `android/` in Android Studio, build and install, then set the robot's host, port, and optional token in the Config tab.

**Standalone tools**

```bash
python controllers/ps4_sender.py [ROBOT_IP]                         # PS4 driving (20 Hz)
python controllers/face_follow_controller.py --backend mediapipe --stream
python controllers/cam_jetson_controller.py                         # HSV colour tracking
python -m face_detection.bench --backend yunet --stream
python -m object_tracking.bench --backend sift --stream
python -m lidar.viewer --port /dev/ttyUSB0 --web-port 8092
python -m rl_policy.benchmark
python -m rl_policy.sim_test [--real-motors]
```

## Configuration

Settings are read from `.env` (see `.env.example`):

| Variable | Default in code | Purpose |
|---|---|---|
| `ROBOT_IP` | `127.0.0.1` (API) | Address of the motor daemon |
| `UDP_PORT` | `5555` | Motor command port |
| `RELAY_PORT` | `5556` | Receiver status port (`?` query) |
| `PATH_RELAY_PORT` | `5557` | API path-recording relay |
| `API_PORT` | `8080` | API server port |
| `API_TOKEN` | unset | Bearer token; auth is disabled when unset |

`ps4_sender.py` sends directly to `ROBOT_IP:UDP_PORT` unless `RELAY_PORT` is set, in which case it sends to a local relay instead.

## UDP motor protocol

Packets go to the receiver on UDP `5555`. Floats are little-endian `float32`.

| Cmd | Payload | Effect |
|---|---|---|
| `D` | `<ffff` vx, vy, trans_speed, rot_speed | Drive: unit direction (vx, vy), translation speed and rotation speed in turns/s; mixed to wheels on the receiver. Passed through the safety filter and health scaling. |
| `W` | `<ffff` BL, FL, BR, FR | Per-wheel velocities in turns/s (nodes 0–3). Net motion is safety-checked. |
| `S` | none | Soft stop: zero velocity, stay armed |
| `E` | none | E-stop: stop all axes, then re-arm after 0.3 s |
| `T` | `<B` enabled | Enable or disable the safety filter |
| `C` | `<iif` min_mm, slow_mm, fov_half_deg | Configure the safety filter |
| `Q` | none | Shut the receiver down |

Status: send `?` to UDP `5556`. The reply is JSON with connected/armed motors, errors, axis states, positions, currents, velocity setpoints, bus voltage, safety-filter state, health status, and uptime.

## HTTP API overview

The FastAPI app documents itself at `/docs` (Swagger) and `/redoc`. `GET /` returns an index of the main endpoint groups. Long-running modes (face, track, color, obstacles, rl) follow the same pattern: `POST /start`, target selection (`/click` + `/confirm` or `/set_ref`), `POST /reset`, `POST /stop`, `GET /status`, and an MJPEG `GET /stream`.

## Key parameters

Values from the source code:

| Parameter | Value | Source |
|---|---|---|
| Motor velocity limit | 10.0 turns/s | `robot/motor_control.py`, `api/udp.py` |
| Motor current limit | 30.0 A | `universal_receiver.py` |
| ODrive velocity ramp | 10.0 turns/s² | `robot/motor_control.py` |
| CAN bitrate | 1 Mbps | `robot/can_bus.py`, `universal_receiver.py` |
| Gear ratio / wheel diameter | 16:90 / 9.55 cm (empirically tuned) | `robot/constants.py` |
| Receiver watchdog / idle disarm | 0.5 s / 10 s | `universal_receiver.py` |
| PS4 sender rate | 20 Hz | `controllers/ps4_sender.py` |
| Face / object / colour tracking control rate | 20 Hz | `api/routers/{face,object_track,color_track}.py` |
| Timed move / path playback rate | 50 Hz | `api/udp.py` |
| RL policy rate | 15 Hz | `api/routers/rl_track.py` |
| RL input image | 64 × 64 | `rl_policy/inference.py` |
| Safety filter defaults | 250 mm min, 800 mm slow, ±60° | `robot/safety_filter.py` |
| Thermal warn / critical | 75 °C / 85 °C | `robot/health_monitor.py` |
| Bus voltage low / critical | 10.0 V / 9.0 V | `robot/health_monitor.py` |

## Status and limitations

- Real-world testing of the tracking modes and the RL policy has been qualitative only (observed behaviour on the robot). No quantitative real-world results are reported here.
- The RL training code and environment are not in this repository.
- The Android app and the browser RL viewer list some tracker names (CSRT, ORB, AKAZE, LightGlue, ViTTrack) that the current `object_tracking` registry does not provide. Use `sift`, `histogram`, `nanotrack`, `mixformer`, or `litetrack`.
- `commands.txt` refers to `python -m obstacle_detection.viewer`, which is not in this branch. Obstacle detection is available through the API (`/api/obstacles`, `/viewer/obstacles`).
