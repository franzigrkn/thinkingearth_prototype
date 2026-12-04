#!/usr/bin/env python3
"""Export global HDF5 forecast fields as E2CC image-sequence features.

Supports two export modes:

  rollout   Export all lead times for a single initialization timestamp.
            The E2CC timeline shows the forecast evolution from the init
            time through the final lead time.

  paired    (Legacy) Pair predictions at one lead time with references at
            another lead time across initialization timestamps.

The source HDF5 file is never modified. Output fields are converted to 8-bit
grayscale JPEG textures supported by E2CC's timestamped-sequence decoder.
Physical units and normalization details are retained in a JSON manifest
alongside E2CC feature metadata.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import h5py
import numpy as np
from PIL import Image

# ---------------------------------------------------------------------------
# Per-variable defaults
# ---------------------------------------------------------------------------

VARIABLE_DEFAULTS: dict[str, dict[str, Any]] = {
    "t2m": {
        "standard_name": "air_temperature",
        "long_name": "2-metre temperature",
        "source_unit": "K",
        "display_unit": "K",
        "display_scale": 1.0,
        "display_min": 200.0,
        "display_max": 325.0,
        "colormap": "inferno",
    },
    "z500": {
        "standard_name": "geopotential",
        "long_name": "Geopotential height at 500 hPa",
        "source_unit": "m2 s-2",
        "display_unit": "m2 s-2",
        "display_scale": 1.0,
        "display_min": 44000.0,
        "display_max": 59000.0,
        "colormap": "viridis",
    },
    "tcwv": {
        "standard_name": "atmosphere_mass_content_of_water_vapor",
        "long_name": "Total column water vapour",
        "source_unit": "kg m-2",
        "display_unit": "kg m-2",
        "display_scale": 1.0,
        "display_min": 0.0,
        "display_max": 80.0,
        "colormap": "viridis",
    },
    "u10m": {
        "standard_name": "eastward_wind",
        "long_name": "10-metre U wind component",
        "source_unit": "m s-1",
        "display_unit": "m s-1",
        "display_scale": 1.0,
        "display_min": -30.0,
        "display_max": 30.0,
        "colormap": "coolwarm",
    },
    "v10m": {
        "standard_name": "northward_wind",
        "long_name": "10-metre V wind component",
        "source_unit": "m s-1",
        "display_unit": "m s-1",
        "display_scale": 1.0,
        "display_min": -25.0,
        "display_max": 25.0,
        "colormap": "coolwarm",
    },
    "q850": {
        "standard_name": "specific_humidity",
        "long_name": "Specific humidity at 850 hPa",
        "source_unit": "kg kg-1",
        "display_unit": "g kg-1",
        "display_scale": 1000.0,
        "display_min": 0.0,
        "display_max": 25.0,
        "pressure_level_hpa": 850,
        "colormap": "viridis",
    },
    "q925": {
        "standard_name": "specific_humidity",
        "long_name": "Specific humidity at 925 hPa",
        "source_unit": "kg kg-1",
        "display_unit": "g kg-1",
        "display_scale": 1000.0,
        "display_min": 0.0,
        "display_max": 25.0,
        "pressure_level_hpa": 925,
        "colormap": "viridis",
    },
    "q1000": {
        "standard_name": "specific_humidity",
        "long_name": "Specific humidity at 1000 hPa",
        "source_unit": "kg kg-1",
        "display_unit": "g kg-1",
        "display_scale": 1000.0,
        "display_min": 0.0,
        "display_max": 25.0,
        "pressure_level_hpa": 1000,
        "colormap": "viridis",
    },
}


def get_variable_config(channel: str, args: argparse.Namespace) -> dict[str, Any]:
    """Merge per-variable defaults with any explicit CLI overrides."""
    defaults = VARIABLE_DEFAULTS.get(channel, {})
    config: dict[str, Any] = {
        "standard_name": defaults.get("standard_name", channel),
        "long_name": defaults.get("long_name", channel),
        "source_unit": defaults.get("source_unit", "unknown"),
        "display_unit": defaults.get("display_unit", "unknown"),
        "display_scale": defaults.get("display_scale", 1.0),
        "display_min": defaults.get("display_min", 0.0),
        "display_max": defaults.get("display_max", 1.0),
        "colormap": defaults.get("colormap", "viridis"),
    }
    if "pressure_level_hpa" in defaults:
        config["pressure_level_hpa"] = defaults["pressure_level_hpa"]

    if args.display_min is not None:
        config["display_min"] = args.display_min
    if args.display_max is not None:
        config["display_max"] = args.display_max
    if args.display_scale is not None:
        config["display_scale"] = args.display_scale
    if args.colormap is not None:
        config["colormap"] = args.colormap

    return config


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export HDF5 forecast fields as E2CC image-sequence features."
    )
    parser.add_argument("input", type=Path, help="Source HDF5 file")
    parser.add_argument("output", type=Path, help="Output directory")
    parser.add_argument("--channel", default="t2m", help="Channel to export")
    parser.add_argument(
        "--mode",
        choices=["rollout", "paired"],
        default="rollout",
        help="Export mode (default: rollout)",
    )
    parser.add_argument(
        "--init-time",
        default=None,
        help="Initialization timestamp as ISO UTC string for rollout mode "
        "(e.g. 2018-06-13T06:00:00)",
    )
    parser.add_argument("--model-name", default="Earth as a Graph")
    parser.add_argument(
        "--checkpoint",
        default=(
            "base_swin64_grouping3_mh4_segm_low_res_learned_ups_"
            "one_head_0.01_vis_paolo"
        ),
    )
    parser.add_argument("--ensemble-index", type=int, default=0)
    parser.add_argument("--step-hours", type=float, default=6.0)
    parser.add_argument(
        "--display-min",
        type=float,
        default=None,
        help="Override display-range minimum",
    )
    parser.add_argument(
        "--display-max",
        type=float,
        default=None,
        help="Override display-range maximum",
    )
    parser.add_argument(
        "--display-scale",
        type=float,
        default=None,
        help="Override source-to-display scale factor",
    )
    parser.add_argument("--colormap", default=None, help="Override colormap")
    parser.add_argument("--playback-duration", type=float, default=14.0)
    parser.add_argument(
        "--jpeg-quality",
        type=int,
        default=99,
        help="JPEG quality from 1 to 100 (default: 99, matching E2CC)",
    )

    # Legacy paired-mode arguments
    parser.add_argument("--prediction-lead-index", type=int, default=1)
    parser.add_argument("--reference-lead-index", type=int, default=0)

    return parser.parse_args()


def write_grayscale_jpeg(path: Path, pixels: np.ndarray, quality: int) -> None:
    """Write a 2-D uint8 field like E2CC's RenderUint8ToImages operation."""
    if pixels.ndim != 2 or pixels.dtype != np.uint8:
        raise ValueError("JPEG pixels must be a two-dimensional uint8 array")
    if quality < 1 or quality > 100:
        raise ValueError("JPEG quality must be between 1 and 100")

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(pixels).save(
        path,
        format="JPEG",
        quality=quality,
    )


def iso_utc(unix_seconds: float) -> str:
    return (
        datetime.fromtimestamp(unix_seconds, timezone.utc)
        .replace(tzinfo=None)
        .isoformat(timespec="seconds")
    )


def filename_timestamp(unix_seconds: float) -> str:
    return iso_utc(unix_seconds).replace(":", "-") + "Z"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_coordinates(lat: np.ndarray, lon: np.ndarray) -> int:
    if lat.shape != (721,) or lon.shape != (1440,):
        raise ValueError(
            f"Expected a 721 x 1440 ERA5 grid, got {lat.size} x {lon.size}"
        )
    if not np.allclose(np.diff(lat), -0.25):
        raise ValueError(
            "Latitude must descend north-to-south in 0.25 degree steps"
        )
    if not np.allclose(np.diff(lon), 0.25):
        raise ValueError("Longitude must ascend in 0.25 degree steps")
    if not np.isclose(lat[0], 90.0) or not np.isclose(lat[-1], -90.0):
        raise ValueError("Latitude must span 90 to -90 degrees")
    if not np.isclose(lon[0], 0.0) or not np.isclose(lon[-1], 359.75):
        raise ValueError("Longitude must span 0 to 359.75 degrees")

    split = int(np.searchsorted(lon, 180.0))
    if split != 720:
        raise ValueError(
            f"Expected longitude split at column 720, got {split}"
        )
    return split


def prepare_texture(
    field: np.ndarray,
    longitude_split: int,
    display_scale: float,
    display_min: float,
    display_max: float,
    source_unit: str,
    display_unit: str,
) -> tuple[np.ndarray, dict[str, Any]]:
    if field.shape != (721, 1440):
        raise ValueError(f"Unexpected field shape: {field.shape}")
    if not np.isfinite(field).all():
        raise ValueError("Field contains NaN or infinite values")
    if display_max <= display_min:
        raise ValueError("Display maximum must be greater than display minimum")

    equirectangular = np.concatenate(
        (field[:, longitude_split:], field[:, :longitude_split]), axis=1
    )
    display_values = equirectangular.astype(np.float64) * display_scale
    normalized = np.clip(
        (display_values - display_min) / (display_max - display_min), 0.0, 1.0
    )
    pixels = np.rint(normalized * 255.0).astype(np.uint8)

    statistics = {
        f"source_min ({source_unit})": float(field.min()),
        f"source_max ({source_unit})": float(field.max()),
        f"display_min ({display_unit})": float(display_values.min()),
        f"display_max ({display_unit})": float(display_values.max()),
        "clipped_below_display_range": int((display_values < display_min).sum()),
        "clipped_above_display_range": int((display_values > display_max).sum()),
    }
    return pixels, statistics


def image_feature(
    *,
    name: str,
    active: bool,
    sources: dict[str, str],
    colormap: str,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    return {
        "name": name,
        "active": active,
        "type": "Image",
        "projection": "latlong",
        "colormap": colormap,
        "flip_u": False,
        "flip_v": False,
        "latlon_min": [-90.0, -180.0],
        "latlon_max": [90.0, 180.0],
        "sources": sources,
        "remapping": {
            "input_min": 0.0,
            "input_max": 1.0,
            "output_min": 0.0,
            "output_max": 1.0,
            "output_gamma": 1.0,
        },
        "meta": metadata,
    }


def find_timestamp_index(
    timestamps: np.ndarray, init_time_str: str, step_hours: float
) -> int:
    """Resolve an ISO init-time string to an index into the timestamp array."""
    try:
        dt = datetime.fromisoformat(init_time_str)
    except ValueError:
        raise ValueError(
            f"Cannot parse --init-time {init_time_str!r} as ISO datetime"
        )
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    target = dt.timestamp()
    diffs = np.abs(timestamps - target)
    idx = int(np.argmin(diffs))
    if diffs[idx] > step_hours * 3600.0:
        available = [iso_utc(float(t)) for t in timestamps[:5]]
        raise ValueError(
            f"No timestamp within {step_hours} h of {init_time_str}; "
            f"first available: {available}"
        )
    return idx


# ---------------------------------------------------------------------------
# Rollout export
# ---------------------------------------------------------------------------


def export_rollout(args: argparse.Namespace) -> None:
    """Export a forecast rollout: one init time, all lead times."""
    input_path = args.input.resolve()
    output_dir = args.output.resolve()
    if not input_path.is_file():
        raise FileNotFoundError(input_path)

    var_cfg = get_variable_config(args.channel, args)

    with h5py.File(input_path, "r") as source:
        required = {"fields", "timestamp", "lead_time", "channel", "lat", "lon"}
        missing = sorted(required.difference(source.keys()))
        if missing:
            raise ValueError(f"Missing HDF5 datasets: {', '.join(missing)}")

        fields = source["fields"]
        timestamps = source["timestamp"][...]
        lead_times = source["lead_time"][...]
        channels = [v.decode("utf-8") for v in source["channel"][...]]
        lat = source["lat"][...]
        lon = source["lon"][...]
        longitude_split = validate_coordinates(lat, lon)

        if args.channel not in channels:
            raise ValueError(
                f"Unknown channel {args.channel!r}; "
                f"available: {', '.join(channels)}"
            )
        channel_index = channels.index(args.channel)

        if args.ensemble_index < 0 or args.ensemble_index >= fields.shape[2]:
            raise ValueError(
                f"Invalid ensemble index {args.ensemble_index}; "
                f"size is {fields.shape[2]}"
            )

        if args.init_time is None:
            ts_idx = 0
            print(
                f"No --init-time given; using first timestamp: "
                f"{iso_utc(float(timestamps[0]))}"
            )
        else:
            ts_idx = find_timestamp_index(
                timestamps, args.init_time, args.step_hours
            )

        init_unix = float(timestamps[ts_idx])
        init_iso = iso_utc(init_unix)
        step_seconds = args.step_hours * 3600.0

        print(f"Channel: {args.channel} ({var_cfg['long_name']})")
        print(f"Init time: {init_iso}")
        print(f"Lead times: {len(lead_times)} steps, "
              f"{float(lead_times[0]):.0f}h to {float(lead_times[-1]):.0f}h")
        print(f"Display range: {var_cfg['display_min']} – "
              f"{var_cfg['display_max']} {var_cfg['display_unit']}")

        sources: dict[str, str] = {}
        frames: list[dict[str, Any]] = []

        for lead_idx, lead_val in enumerate(lead_times):
            lead_hours = float(lead_val)
            valid_unix = init_unix + lead_hours * 3600.0
            valid_iso = iso_utc(valid_unix)
            stamp = filename_timestamp(valid_unix)

            relative = Path("textures") / "rollout" / f"{stamp}.jpg"
            abs_path = output_dir / relative

            field = fields[
                ts_idx,
                lead_idx,
                args.ensemble_index,
                channel_index,
                :,
                :,
            ]

            pixels, stats = prepare_texture(
                field,
                longitude_split,
                var_cfg["display_scale"],
                var_cfg["display_min"],
                var_cfg["display_max"],
                var_cfg["source_unit"],
                var_cfg["display_unit"],
            )
            write_grayscale_jpeg(abs_path, pixels, args.jpeg_quality)

            sources[valid_iso] = "./" + relative.as_posix()
            frames.append(
                {
                    "valid_time_utc": valid_iso,
                    "lead_hours": lead_hours,
                    "lead_index": lead_idx,
                    "file": relative.as_posix(),
                    "sha256": sha256(abs_path),
                    "statistics": stats,
                }
            )

    if not frames:
        raise ValueError("No frames were produced")

    max_lead = float(lead_times[-1])
    common_metadata: dict[str, Any] = {
        "model_name": args.model_name,
        "checkpoint": args.checkpoint,
        "variable": args.channel,
        "standard_name": var_cfg["standard_name"],
        "long_name": var_cfg["long_name"],
        "source_unit": var_cfg["source_unit"],
        "display_unit": var_cfg["display_unit"],
        "source_to_display_scale": var_cfg["display_scale"],
        "display_range": [var_cfg["display_min"], var_cfg["display_max"]],
        "grid_resolution_degrees": 0.25,
        "texture_longitude_range": [-180.0, 179.75],
        "texture_latitude_order": "north_to_south",
        "texture_format": "JPEG grayscale 8-bit",
        "jpeg_quality": args.jpeg_quality,
        "jpeg_mode": "grayscale (L)",
        "jpeg_encoder": (
            "baseline Pillow defaults, matching E2CC RenderUint8ToImages"
        ),
        "ensemble_index": args.ensemble_index,
        "export_mode": "rollout",
        "init_time_utc": init_iso,
        "max_lead_hours": max_lead,
        "role": "rollout_prediction",
    }
    if "pressure_level_hpa" in var_cfg:
        common_metadata["pressure_level_hpa"] = var_cfg["pressure_level_hpa"]

    e2cc_metadata = {
        "features": [
            image_feature(
                name=(
                    f"{args.model_name} — {args.channel} "
                    f"rollout (init {init_iso}, 0–{max_lead:.0f} h)"
                ),
                active=True,
                sources=sources,
                colormap=var_cfg["colormap"],
                metadata=common_metadata,
            ),
        ],
        "options": {
            "utc_start_time": frames[0]["valid_time_utc"],
            "utc_end_time": frames[-1]["valid_time_utc"],
            "playback_duration": args.playback_duration,
            "play": False,
        },
    }

    manifest = {
        "schema_version": 2,
        "source_file": input_path.name,
        "source_file_sha256": sha256(input_path),
        "model": {
            "name": args.model_name,
            "checkpoint": args.checkpoint,
        },
        "export": common_metadata,
        "rollout": {
            "init_time_utc": init_iso,
            "init_timestamp_index": ts_idx,
            "step_hours": args.step_hours,
            "lead_times_hours": [float(lt) for lt in lead_times],
            "total_frames": len(frames),
        },
        "frame_count": len(frames),
        "frames": frames,
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    metadata_path = output_dir / f"{args.channel}.e2cc.json"
    manifest_path = output_dir / f"{args.channel}.manifest.json"
    metadata_path.write_text(
        json.dumps(e2cc_metadata, indent=2) + "\n", encoding="utf-8"
    )
    manifest_path.write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )

    print(f"Exported {len(frames)} rollout frames for {args.channel}")
    print(f"E2CC metadata: {metadata_path}")
    print(f"Manifest: {manifest_path}")


# ---------------------------------------------------------------------------
# Legacy paired export
# ---------------------------------------------------------------------------


def export_paired(args: argparse.Namespace) -> None:
    """Legacy mode: pair lead-1 predictions with lead-0 references."""
    input_path = args.input.resolve()
    output_dir = args.output.resolve()
    if not input_path.is_file():
        raise FileNotFoundError(input_path)

    var_cfg = get_variable_config(args.channel, args)

    with h5py.File(input_path, "r") as source:
        required = {"fields", "timestamp", "lead_time", "channel", "lat", "lon"}
        missing = sorted(required.difference(source.keys()))
        if missing:
            raise ValueError(f"Missing HDF5 datasets: {', '.join(missing)}")

        fields = source["fields"]
        timestamps = source["timestamp"][...]
        lead_times = source["lead_time"][...]
        channels = [v.decode("utf-8") for v in source["channel"][...]]
        lat = source["lat"][...]
        lon = source["lon"][...]
        longitude_split = validate_coordinates(lat, lon)

        if args.channel not in channels:
            raise ValueError(
                f"Unknown channel {args.channel!r}; "
                f"available: {', '.join(channels)}"
            )
        channel_index = channels.index(args.channel)

        for index_name, index, size in (
            ("ensemble", args.ensemble_index, fields.shape[2]),
            ("prediction lead", args.prediction_lead_index, fields.shape[1]),
            ("reference lead", args.reference_lead_index, fields.shape[1]),
        ):
            if index < 0 or index >= size:
                raise ValueError(
                    f"Invalid {index_name} index {index}; size is {size}"
                )

        timestamp_lookup = {
            round(float(v), 6): i for i, v in enumerate(timestamps)
        }
        step_seconds = args.step_hours * 3600.0
        prediction_lead = float(lead_times[args.prediction_lead_index])
        reference_lead = float(lead_times[args.reference_lead_index])

        prediction_sources: dict[str, str] = {}
        reference_sources: dict[str, str] = {}
        frames: list[dict[str, Any]] = []

        for pred_ts_idx, pred_ts in enumerate(timestamps):
            valid_ts = float(pred_ts) + prediction_lead * step_seconds
            ref_ts = valid_ts - reference_lead * step_seconds
            ref_ts_idx = timestamp_lookup.get(round(ref_ts, 6))
            if ref_ts_idx is None:
                continue

            valid_time = iso_utc(valid_ts)
            stamp = filename_timestamp(valid_ts)
            pred_rel = Path("textures") / "prediction" / f"{stamp}.jpg"
            ref_rel = Path("textures") / "temporary_reference" / f"{stamp}.jpg"
            pred_path = output_dir / pred_rel
            ref_path = output_dir / ref_rel

            pred_field = fields[
                pred_ts_idx,
                args.prediction_lead_index,
                args.ensemble_index,
                channel_index,
                :,
                :,
            ]
            ref_field = fields[
                ref_ts_idx,
                args.reference_lead_index,
                args.ensemble_index,
                channel_index,
                :,
                :,
            ]

            pred_pixels, pred_stats = prepare_texture(
                pred_field,
                longitude_split,
                var_cfg["display_scale"],
                var_cfg["display_min"],
                var_cfg["display_max"],
                var_cfg["source_unit"],
                var_cfg["display_unit"],
            )
            ref_pixels, ref_stats = prepare_texture(
                ref_field,
                longitude_split,
                var_cfg["display_scale"],
                var_cfg["display_min"],
                var_cfg["display_max"],
                var_cfg["source_unit"],
                var_cfg["display_unit"],
            )
            write_grayscale_jpeg(pred_path, pred_pixels, args.jpeg_quality)
            write_grayscale_jpeg(ref_path, ref_pixels, args.jpeg_quality)

            prediction_sources[valid_time] = "./" + pred_rel.as_posix()
            reference_sources[valid_time] = "./" + ref_rel.as_posix()
            frames.append(
                {
                    "valid_time_utc": valid_time,
                    "prediction": {
                        "source_timestamp_utc": iso_utc(float(pred_ts)),
                        "lead_index": args.prediction_lead_index,
                        "lead_value": prediction_lead,
                        "file": pred_rel.as_posix(),
                        "sha256": sha256(pred_path),
                        "statistics": pred_stats,
                    },
                    "temporary_reference": {
                        "source_timestamp_utc": iso_utc(ref_ts),
                        "lead_index": args.reference_lead_index,
                        "lead_value": reference_lead,
                        "file": ref_rel.as_posix(),
                        "sha256": sha256(ref_path),
                        "statistics": ref_stats,
                    },
                }
            )

    if not frames:
        raise ValueError(
            "No temporally aligned prediction/reference frames were found"
        )

    common_metadata: dict[str, Any] = {
        "model_name": args.model_name,
        "checkpoint": args.checkpoint,
        "variable": args.channel,
        "standard_name": var_cfg["standard_name"],
        "long_name": var_cfg["long_name"],
        "source_unit": var_cfg["source_unit"],
        "display_unit": var_cfg["display_unit"],
        "source_to_display_scale": var_cfg["display_scale"],
        "display_range": [var_cfg["display_min"], var_cfg["display_max"]],
        "grid_resolution_degrees": 0.25,
        "texture_longitude_range": [-180.0, 179.75],
        "texture_latitude_order": "north_to_south",
        "texture_format": "JPEG grayscale 8-bit",
        "jpeg_quality": args.jpeg_quality,
        "jpeg_mode": "grayscale (L)",
        "jpeg_encoder": (
            "baseline Pillow defaults, matching E2CC RenderUint8ToImages"
        ),
        "ensemble_index": args.ensemble_index,
        "export_mode": "paired",
    }
    if "pressure_level_hpa" in var_cfg:
        common_metadata["pressure_level_hpa"] = var_cfg["pressure_level_hpa"]

    e2cc_metadata = {
        "features": [
            image_feature(
                name=(
                    f"{args.model_name} — {args.channel} prediction "
                    f"(+{args.step_hours:g} h)"
                ),
                active=True,
                sources=prediction_sources,
                colormap=var_cfg["colormap"],
                metadata={**common_metadata, "role": "prediction"},
            ),
            image_feature(
                name=(
                    f"{args.model_name} — {args.channel} temporary reference"
                ),
                active=False,
                sources=reference_sources,
                colormap=var_cfg["colormap"],
                metadata={
                    **common_metadata,
                    "role": "temporary_reference",
                    "warning": (
                        "This layer is another model prediction, "
                        "not ERA5 ground truth."
                    ),
                },
            ),
        ],
        "options": {
            "utc_start_time": frames[0]["valid_time_utc"],
            "utc_end_time": frames[-1]["valid_time_utc"],
            "playback_duration": args.playback_duration,
            "play": False,
        },
    }

    manifest = {
        "schema_version": 2,
        "source_file": input_path.name,
        "source_file_sha256": sha256(input_path),
        "model": {
            "name": args.model_name,
            "checkpoint": args.checkpoint,
        },
        "export": common_metadata,
        "pairing": {
            "temporal_resolution_hours": args.step_hours,
            "prediction_lead_index": args.prediction_lead_index,
            "temporary_reference_lead_index": args.reference_lead_index,
            "temporary_reference_is_ground_truth": False,
        },
        "frame_count": len(frames),
        "frames": frames,
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    metadata_path = output_dir / f"{args.channel}.e2cc.json"
    manifest_path = output_dir / f"{args.channel}.manifest.json"
    metadata_path.write_text(
        json.dumps(e2cc_metadata, indent=2) + "\n", encoding="utf-8"
    )
    manifest_path.write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )

    print(f"Exported {len(frames)} aligned frames for {args.channel}")
    print(f"E2CC metadata: {metadata_path}")
    print(f"Manifest: {manifest_path}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    args = parse_args()
    if args.mode == "rollout":
        export_rollout(args)
    else:
        export_paired(args)


if __name__ == "__main__":
    main()
