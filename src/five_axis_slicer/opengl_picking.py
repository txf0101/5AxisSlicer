"""Coordinate-preserving CPU picking math and persistent HiDPI picking FBO."""

from __future__ import annotations

from typing import Any

import numpy as np


def screen_segment_distance_and_fraction(
    point: np.ndarray,
    start: np.ndarray,
    end: np.ndarray,
) -> tuple[float, float]:
    segment = end - start
    length_sq = float(np.dot(segment, segment))
    if length_sq <= 1e-12:
        return float(np.linalg.norm(point - start)), 0.0
    fraction = max(0.0, min(1.0, float(np.dot(point - start, segment) / length_sq)))
    projection = start + fraction * segment
    return float(np.linalg.norm(point - projection)), fraction


def unproject_screen_ray(
    x: float,
    y: float,
    width: int,
    height: int,
    mvp: np.ndarray,
) -> tuple[np.ndarray, np.ndarray] | None:
    if width <= 0 or height <= 0:
        return None
    try:
        inverse = np.linalg.inv(np.asarray(mvp, dtype=np.float64))
    except np.linalg.LinAlgError:
        return None
    ndc_x = 2.0 * float(x) / float(width) - 1.0
    ndc_y = 1.0 - 2.0 * float(y) / float(height)
    near = inverse @ np.array((ndc_x, ndc_y, -1.0, 1.0), dtype=np.float64)
    far = inverse @ np.array((ndc_x, ndc_y, 1.0, 1.0), dtype=np.float64)
    if abs(float(near[3])) <= 1e-12 or abs(float(far[3])) <= 1e-12:
        return None
    origin = near[:3] / near[3]
    far_point = far[:3] / far[3]
    direction = far_point - origin
    length = float(np.linalg.norm(direction))
    if length <= 1e-12 or not np.isfinite(direction).all():
        return None
    return origin, direction / length


def ray_triangle_intersection(
    origin: np.ndarray,
    direction: np.ndarray,
    triangle: np.ndarray,
) -> float | None:
    first, second, third = np.asarray(triangle, dtype=np.float64)
    edge_one = second - first
    edge_two = third - first
    cross = np.cross(direction, edge_two)
    determinant = float(np.dot(edge_one, cross))
    if abs(determinant) <= 1e-10:
        return None
    inverse = 1.0 / determinant
    offset = origin - first
    u = inverse * float(np.dot(offset, cross))
    if u < -1e-9 or u > 1.0 + 1e-9:
        return None
    second_cross = np.cross(offset, edge_one)
    v = inverse * float(np.dot(direction, second_cross))
    if v < -1e-9 or u + v > 1.0 + 1e-9:
        return None
    distance = inverse * float(np.dot(edge_two, second_cross))
    return distance if distance >= 0.0 else None


def distance_to_screen_segment(
    point: np.ndarray,
    start: np.ndarray,
    end: np.ndarray,
) -> float:
    return screen_segment_distance_and_fraction(point, start, end)[0]


def encode_pick_color(identifier: int) -> tuple[float, float, float, float]:
    identifier = max(0, min(int(identifier), 0xFFFFFF))
    return (
        (identifier & 0xFF) / 255.0,
        ((identifier >> 8) & 0xFF) / 255.0,
        ((identifier >> 16) & 0xFF) / 255.0,
        1.0,
    )


def hidpi_pick_viewport_and_pixel(
    logical_width: int,
    logical_height: int,
    pos_x: float,
    pos_y: float,
    dpr: float,
) -> tuple[int, int, int, int]:
    """Scale logical widget dimensions and cursor coordinates by DPR to GL pixels."""
    scale = max(0.5, float(dpr)) if np.isfinite(dpr) else 1.0
    px_w = max(1, round(float(logical_width) * scale))
    px_h = max(1, round(float(logical_height) * scale))
    scaled_x = round(float(pos_x) * scale)
    scaled_y = round(float(pos_y) * scale)
    read_x = max(0, min(px_w - 1, scaled_x))
    read_y = max(0, min(px_h - 1, px_h - scaled_y - 1))
    return px_w, px_h, read_x, read_y


def _allocate_fbo_attachments(fbo: PersistentPickingFBO, target_w: int, target_h: int) -> bool:
    from OpenGL.GL import (
        GL_COLOR_ATTACHMENT0,
        GL_DEPTH_ATTACHMENT,
        GL_DEPTH_COMPONENT24,
        GL_FRAMEBUFFER,
        GL_FRAMEBUFFER_COMPLETE,
        GL_NEAREST,
        GL_RENDERBUFFER,
        GL_RGBA,
        GL_TEXTURE_2D,
        GL_TEXTURE_MAG_FILTER,
        GL_TEXTURE_MIN_FILTER,
        GL_UNSIGNED_BYTE,
        glBindFramebuffer,
        glBindRenderbuffer,
        glBindTexture,
        glCheckFramebufferStatus,
        glFramebufferRenderbuffer,
        glFramebufferTexture2D,
        glGenFramebuffers,
        glGenRenderbuffers,
        glGenTextures,
        glRenderbufferStorage,
        glTexImage2D,
        glTexParameteri,
    )

    if not fbo.framebuffer:
        fbo.framebuffer = int(glGenFramebuffers(1))
    if not fbo.texture:
        fbo.texture = int(glGenTextures(1))
    if not fbo.depth:
        fbo.depth = int(glGenRenderbuffers(1))
    glBindTexture(GL_TEXTURE_2D, fbo.texture)
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, target_w, target_h, 0, GL_RGBA, GL_UNSIGNED_BYTE, None)
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST)
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST)
    glBindRenderbuffer(GL_RENDERBUFFER, fbo.depth)
    glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT24, target_w, target_h)
    glBindFramebuffer(GL_FRAMEBUFFER, fbo.framebuffer)
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, fbo.texture, 0)
    glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, fbo.depth)
    fbo.width = target_w
    fbo.height = target_h
    fbo.allocations += 1
    return bool(glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE)


class PersistentPickingFBO:
    """Reusable offscreen RGBA+Depth picking framebuffer resized only when size changes."""

    def __init__(self) -> None:
        self.framebuffer = 0
        self.texture = 0
        self.depth = 0
        self.width = 0
        self.height = 0
        self.allocations = 0

    def ensure(self, px_w: int, px_h: int) -> bool:
        """Bind existing FBO if size matches; otherwise allocate/resize attachments."""
        target_w, target_h = max(1, int(px_w)), max(1, int(px_h))
        if (
            self.framebuffer
            and self.texture
            and self.depth
            and self.width == target_w
            and self.height == target_h
        ):
            from OpenGL.GL import GL_FRAMEBUFFER, glBindFramebuffer

            glBindFramebuffer(GL_FRAMEBUFFER, self.framebuffer)
            return True
        return _allocate_fbo_attachments(self, target_w, target_h)

    def release(self) -> None:
        """Delete cached GL attachments if a GL context is active."""
        if not (self.framebuffer or self.texture or self.depth):
            return
        try:
            from OpenGL.GL import glDeleteFramebuffers, glDeleteRenderbuffers, glDeleteTextures

            if self.depth:
                glDeleteRenderbuffers(1, [self.depth])
            if self.texture:
                glDeleteTextures(1, [self.texture])
            if self.framebuffer:
                glDeleteFramebuffers(1, [self.framebuffer])
        except Exception:
            pass
        self.framebuffer = self.texture = self.depth = 0
        self.width = self.height = 0


def _decode_pick_pixel(read_x: int, read_y: int) -> int:
    from OpenGL.GL import GL_RGBA, GL_UNSIGNED_BYTE, glReadPixels

    pixel = glReadPixels(read_x, read_y, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE)
    values = np.frombuffer(pixel, dtype=np.uint8)
    if values.size < 3:
        return 0
    return int(values[0]) | (int(values[1]) << 8) | (int(values[2]) << 16)


def _restore_after_pick(viewer: Any, previous_fb: int, px_w: int, px_h: int) -> None:
    from OpenGL.GL import (
        GL_BLEND,
        GL_FRAMEBUFFER,
        glBindFramebuffer,
        glClearColor,
        glEnable,
        glViewport,
    )

    glBindFramebuffer(GL_FRAMEBUFFER, previous_fb or 0)
    glViewport(0, 0, px_w, px_h)
    glClearColor(0.988, 0.990, 0.992, 1.0)
    glEnable(GL_BLEND)
    viewer.doneCurrent()


def pick_entity_from_fbo(viewer: Any, pos: Any, kind: str) -> tuple[str, str] | None:
    """Color-ID pick using a DPR-scaled, persistently cached offscreen framebuffer."""
    buffer_key = f"{kind}_pick"
    buffer = viewer._buffers.get(buffer_key)
    if (
        viewer._program == 0
        or buffer is None
        or buffer.count == 0
        or viewer.width() <= 0
        or viewer.height() <= 0
    ):
        return None
    from OpenGL.GL import (
        GL_BLEND,
        GL_COLOR_BUFFER_BIT,
        GL_DEPTH_BUFFER_BIT,
        GL_FRAMEBUFFER_BINDING,
        glClear,
        glClearColor,
        glDisable,
        glGetIntegerv,
        glUseProgram,
        glViewport,
    )

    dpr = float(viewer.devicePixelRatioF()) if hasattr(viewer, "devicePixelRatioF") else 1.0
    px_w, px_h, read_x, read_y = hidpi_pick_viewport_and_pixel(
        viewer.width(), viewer.height(), pos.x(), pos.y(), dpr
    )
    fbo: PersistentPickingFBO = viewer._picking_fbo
    previous_fb = 0
    context_ready = False
    try:
        viewer.makeCurrent()
        context_ready = True
        previous_fb = int(glGetIntegerv(GL_FRAMEBUFFER_BINDING))
        if not fbo.ensure(px_w, px_h):
            return None
        glViewport(0, 0, px_w, px_h)
        glDisable(GL_BLEND)
        glClearColor(0.0, 0.0, 0.0, 0.0)
        glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        glUseProgram(viewer._program)
        mvp = (
            viewer._projection_matrix(px_w, px_h) @ viewer._view_matrix() @ viewer._model_transform
        )
        viewer._set_shader_mvp(mvp)
        if kind in {"edge", "vertex"}:
            viewer._draw_buffer("body_pick", line_width=1.0)
        line_width = (11.0 if kind == "vertex" else 9.0) * max(1.0, dpr)
        viewer._draw_buffer(buffer_key, line_width=line_width, depth_bias=0.0008)
        pick_id = _decode_pick_pixel(read_x, read_y)
        return viewer._pick_id_to_entity.get(pick_id)
    except Exception:
        return None
    finally:
        if context_ready:
            _restore_after_pick(viewer, previous_fb, px_w, px_h)


def pick_with_tube_port_fallback(viewer: Any, pos: Any, kind: str) -> Any | None:
    """Resolve primary pick, or fall back to allowed port faces during Tube port picking."""
    from .models import PickHit

    alt_faces = getattr(viewer, "_dual_pick_alt_face_ids", None)
    if not alt_faces or kind != "edge":
        return None
    entity = viewer._pick_entity_by_color_id(pos, "face")
    if entity is not None and entity[0] == "face" and entity[1] in alt_faces:
        return PickHit("face", entity[1], viewer._hit_position_source("face", entity[1], pos))
    hit = viewer._pick_by_projection(pos, "face")
    if hit is not None and hit.entity_id in alt_faces:
        return hit
    return None


_screen_segment_distance_and_fraction = screen_segment_distance_and_fraction
_unproject_screen_ray = unproject_screen_ray
_ray_triangle_intersection = ray_triangle_intersection
_distance_to_screen_segment = distance_to_screen_segment
_encode_pick_color = encode_pick_color
