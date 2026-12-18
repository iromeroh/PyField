"""Starfield light (`LIGH.DAT2` + `REFR.XLIG`) inspection and configuration helpers (H06)."""
from __future__ import annotations

from dataclasses import dataclass, field

from ...errors import PyFieldError

LIGHT_FLAG_DYNAMIC = 0x0001
LIGHT_FLAG_OFF_BY_DEFAULT = 0x0020
LIGHT_FLAG_USE_TEMPERATURE = 0x0100       # DAT2 +48 active as Kelvin color temperature
LIGHT_FLAG_USE_PBR_VALUE = 0x0200
LIGHT_FLAG_EXTERNAL_EMITTANCE = 0x1000


@dataclass
class LightSettings:
    base_key: object
    editor_id: str
    radius: float
    color: tuple[int, int, int]
    power: int
    fov: float
    falloff_exponent: float
    near_clip: float
    exposure_min: float
    exposure_max: float
    fade: float
    flags: int
    light_type: int
    temperature_raw: int
    temperature_active: bool
    light_layer: int | None = None
    volumetric_intensity: float | None = None
    has_ref_override: bool = False
    ref_override: dict | None = None
    diagnostics: list[str] = field(default_factory=list)


def inspect_light(view, load_order=None) -> LightSettings:
    """Resolve effective settings for a `LIGH` base record or a placed `REFR` light reference.

    Distinguishes active fields from inactive mode fields (for example, `temperature_raw` when
    temperature/PBR mode flags are unset) and reports suspicious values in `diagnostics`.
    """
    ref_view = None
    if view.signature == 'REFR':
        ref_view = view
        if load_order is None:
            raise PyFieldError('load_order is required to inspect a placed REFR light')
        base = load_order.resolve(view.base)
        if base is None or base.signature != 'LIGH':
            raise PyFieldError(f'REFR {view.form_key} base {view.base} is not a LIGH record')
    elif view.signature == 'LIGH':
        base = view
    else:
        raise PyFieldError(f'expected LIGH or REFR, got {view.signature}')

    d = base.data
    if d is None:
        raise PyFieldError(f'LIGH {base.form_key} has no DAT2 subrecord')

    flags = int(d.flags)
    temp_active = bool(flags & (LIGHT_FLAG_USE_TEMPERATURE | LIGHT_FLAG_USE_PBR_VALUE))
    fov = float(d.fov)
    fade = float(d.fade)
    ref_override = None
    has_override = False
    diags: list[str] = []

    if ref_view is not None and ref_view.light_data is not None:
        x = ref_view.light_data
        has_override = True
        fov += float(x.fov_offset)
        fade += float(x.fade_offset)
        ref_override = {
            'fov_offset': float(x.fov_offset),
            'fade_offset': float(x.fade_offset),
            'end_distance_cap': float(x.end_distance_cap),
            'shadow_depth_bias': float(x.shadow_depth_bias),
        }

    if float(d.radius) <= 0.0:
        diags.append(f'non-positive radius ({d.radius})')
    temp_raw = int(d.temperature_raw)
    if temp_raw and not (1000 <= temp_raw <= 40000):
        state = 'active' if temp_active else 'inactive (temperature/PBR flag unset)'
        diags.append(f'raw temperature value {temp_raw} ({temp_raw:#x}) is outside 1000-40000 K [{state}]')

    return LightSettings(
        base_key=base.form_key,
        editor_id=base.editor_id or '',
        radius=float(d.radius),
        color=(int(d.color.r), int(d.color.g), int(d.color.b)),
        power=int(d.power),
        fov=fov,
        falloff_exponent=float(d.falloff_exponent),
        near_clip=float(d.near_clip),
        exposure_min=float(d.exposure_min),
        exposure_max=float(d.exposure_max),
        fade=fade,
        flags=flags,
        light_type=int(d.light_type),
        temperature_raw=temp_raw,
        temperature_active=temp_active,
        light_layer=base.light_layer_data if base.light_layer_data is not None else base.light_layer,
        volumetric_intensity=base.volumetric_intensity,
        has_ref_override=has_override,
        ref_override=ref_override,
        diagnostics=diags,
    )


def configure_light(light_view, *, radius: float | None = None, color: tuple[int, int, int] | None = None,
                    power: int | None = None, fov: float | None = None,
                    falloff_exponent: float | None = None, fade: float | None = None,
                    flags: int | None = None):
    """Update typed `LIGH.data` (`DAT2`) fields in place, preserving all untouched bytes."""
    if light_view.signature != 'LIGH':
        raise PyFieldError(f'expected LIGH record, got {light_view.signature}')
    d = light_view.data
    if d is None:
        raise PyFieldError(f'LIGH {light_view.form_key} has no DAT2 subrecord')
    if radius is not None:
        d.radius = float(radius)
    if color is not None:
        r, g, b = color
        d.color.r, d.color.g, d.color.b = int(r), int(g), int(b)
    if power is not None:
        d.power = int(power)
    if fov is not None:
        d.fov = float(fov)
    if falloff_exponent is not None:
        d.falloff_exponent = float(falloff_exponent)
    if fade is not None:
        d.fade = float(fade)
    if flags is not None:
        d.flags = int(flags)
    light_view.data = d
    return light_view
