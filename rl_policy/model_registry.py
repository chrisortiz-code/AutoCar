"""Named deployment profiles for Trace policies exported to TorchScript FP16."""
from __future__ import annotations

from dataclasses import dataclass
import os


@dataclass(frozen=True)
class ModelProfile:
    name: str
    display_name: str
    training_run: str
    depth_range_m: float
    lidar_range_m: float
    lidar_raw_bins: int
    lidar_deploy_rays: int
    state_dim: int
    lidar_sector_count: int
    lidar_embedding_dim: int
    precision: str = "fp16"


MODEL_PROFILES = {
    "depthonly_curriculum_largernet_3000it_2026-12-05_00-06-11": ModelProfile(
        name="depthonly_curriculum_largernet_3000it_2026-12-05_00-06-11",
        display_name="Trace depth only large network (3,000 iters)",
        training_run="2026-12-05_00-06-11",
        depth_range_m=10.0,
        lidar_range_m=30.0,
        lidar_raw_bins=3000,
        lidar_deploy_rays=360,
        state_dim=18,
        lidar_sector_count=12,
        lidar_embedding_dim=128,
    ),
    "depthonly_curriculum_reward_v1_3000it_2026-12-05_11-40-22": ModelProfile(
        name="depthonly_curriculum_reward_v1_3000it_2026-12-05_11-40-22",
        display_name="Trace depth only reward redesign v1 (3,000 iters)",
        training_run="2026-12-05_11-40-22",
        depth_range_m=10.0,
        lidar_range_m=30.0,
        lidar_raw_bins=3000,
        lidar_deploy_rays=360,
        state_dim=18,
        lidar_sector_count=12,
        lidar_embedding_dim=128,
    ),
}
DEFAULT_MODEL = "depthonly_curriculum_reward_v1_3000it_2026-12-05_11-40-22"


def _model_stem(value: str) -> str:
    name = os.path.basename(value).lower()
    if name.endswith("_traced_fp16.pt"):
        return name[:-len("_traced_fp16.pt")]
    if name.endswith(".pt"):
        return name[:-3]
    return name


def get_model_profile(value: str) -> ModelProfile | None:
    return MODEL_PROFILES.get(_model_stem(value))


def checkpoint_path(model: str, checkpoint_dir: str) -> str:
    """Resolve a registered model name or checkpoint filename under checkpoint_dir."""
    name = os.path.basename(model.strip())
    if not name:
        name = DEFAULT_MODEL + ".pt"
    if name.lower().endswith("_traced_fp16.pt"):
        name = name[:-len("_traced_fp16.pt")] + ".pt"
    elif not name.lower().endswith(".pt"):
        name += ".pt"
    return os.path.join(checkpoint_dir, name)
