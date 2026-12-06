package com.autocar.app.data.model

import kotlinx.serialization.Serializable

@Serializable
data class TrackState(
    val status: String = "idle",
    val status_msg: String = "",
    val confidence: Float = 0f,
    val rot_speed: Float = 0f,
    val vx: Float = 0f,
    val fps: Float = 0f,
    val backend: String = "nanotrack",
    val follow: Boolean = false,
    val target_depth: Int = 0,
    val cur_depth: Int = 0,
)

@Serializable
data class SetRefBody(
    val x1: Float,
    val y1: Float,
    val x2: Float,
    val y2: Float,
)

@Serializable
data class TrackStartBody(
    val backend: String = "nanotrack",
    val follow: Boolean = true,
)
