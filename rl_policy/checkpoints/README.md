# Trace depth-only FP16 deployment models

These are actor-only TorchScript FP16 exports. The original IsaacLab PPO checkpoints
remain in the training log folders and are intentionally not copied here (about 281 MB each).

| Name | Source run/checkpoint | Stage 6 evaluation |
|---|---|---|
| `depthonly_curriculum_largernet_3000it_2026-12-05_00-06-11` | `depthonly/2026-12-05_00-06-11/model_2999.pt` | 114 / 384 wins (29.7%) in the recorded fixed Stage 6 comparison |
| `depthonly_curriculum_reward_v1_3000it_2026-12-05_11-40-22` | `depthonly/2026-12-05_11-40-22/model_2999.pt` | Not evaluated in the recorded fixed Stage 6 comparison |

Both models use 64x64 depth input normalized to 10 m; 3,000 training LiDAR rays over 30 m;
360 deployment LiDAR bins over the same range; a six-value target state plus 12 LiDAR sector
values (18 state inputs total); three actions; and a 2-layer, 640-unit LSTM. The registry keeps
these per-model input settings next to the checkpoint names. The reward redesign model is the
current default; the earlier large-network run remains selectable by name.

Only the `_traced_fp16.pt` artifacts are required at inference time. Pass the base model name
with or without `.pt` to the API `checkpoint` field or pass its path to `rl_policy.sim_test`.
The deployment runner automatically finds the adjacent traced FP16 file.

Each exported model was traced with 360 lidar bins and compared against its FP32 source actor;
the observed max action differences on a random input were 0.000256 and 0.000622 respectively.
