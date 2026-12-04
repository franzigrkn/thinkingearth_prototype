# E2CC data export

The exporter converts HDF5 forecast fields to E2CC-compatible image-sequence
features. It requires a Python environment with `h5py`, `numpy`, and `Pillow`.

## Export modes

### Rollout mode (default)

Export all lead times for a single initialization timestamp. The E2CC timeline
shows the forecast evolution from the init time through the final lead time.

```bash
PYTHON=/var/tmp/fgerken/e2cc/earth2-weather-analytics/earth-2-federation/.venv/bin/python

$PYTHON scripts/export_e2cc.py \
  check_data/predictions/predictions_june2018_120h.h5 \
  check_data/e2cc_exports/t2m \
  --channel t2m --mode rollout --init-time 2018-06-13T06:00:00

$PYTHON scripts/export_e2cc.py \
  check_data/predictions/predictions_june2018_120h.h5 \
  check_data/e2cc_exports/z500 \
  --channel z500 --mode rollout --init-time 2018-06-13T06:00:00

$PYTHON scripts/export_e2cc.py \
  check_data/predictions/predictions_june2018_120h.h5 \
  check_data/e2cc_exports/tcwv \
  --channel tcwv --mode rollout --init-time 2018-06-13T06:00:00

$PYTHON scripts/export_e2cc.py \
  check_data/predictions/predictions_june2018_120h.h5 \
  check_data/e2cc_exports/u10m \
  --channel u10m --mode rollout --init-time 2018-06-13T06:00:00

$PYTHON scripts/export_e2cc.py \
  check_data/predictions/predictions_june2018_120h.h5 \
  check_data/e2cc_exports/v10m \
  --channel v10m --mode rollout --init-time 2018-06-13T06:00:00
```

Each rollout export contains:

- `<channel>.e2cc.json`: E2CC image-feature and timeline metadata
- `<channel>.manifest.json`: provenance, normalization, clipping, and checksums
- `textures/rollout/`: one JPEG per lead time, named by valid time

### Paired mode (legacy)

Pair predictions at one lead time with references at another across
initialization timestamps. This was used for the original `q850`/`q925`/`q1000`
specific-humidity exports:

```bash
$PYTHON scripts/export_e2cc.py \
  check_data/predictions_2018.h5 \
  check_data/e2cc_exports/q850 \
  --channel q850 --mode paired
```

## Per-variable defaults

The exporter includes built-in display ranges for known variables:

| Channel | Variable | Source unit | Display range | Colormap |
| --- | --- | --- | --- | --- |
| `t2m` | 2-metre temperature | K | 200 – 325 K | inferno |
| `z500` | Geopotential at 500 hPa | m² s⁻² | 44000 – 59000 m² s⁻² | viridis |
| `tcwv` | Total column water vapour | kg m⁻² | 0 – 80 kg m⁻² | viridis |
| `u10m` | 10-m U wind component | m s⁻¹ | −30 – 30 m s⁻¹ | coolwarm |
| `v10m` | 10-m V wind component | m s⁻¹ | −25 – 25 m s⁻¹ | coolwarm |
| `q850` | Specific humidity 850 hPa | kg kg⁻¹ | 0 – 25 g kg⁻¹ | viridis |
| `q925` | Specific humidity 925 hPa | kg kg⁻¹ | 0 – 25 g kg⁻¹ | viridis |
| `q1000` | Specific humidity 1000 hPa | kg kg⁻¹ | 0 – 25 g kg⁻¹ | viridis |

Override any default with `--display-min`, `--display-max`, `--display-scale`,
or `--colormap`.

## Common details

The exporter converts the source longitude range from `0..359.75` to
`-180..179.75` and normalizes values to the channel's display range. Values
outside the display range are clipped in the textures and recorded in the
manifest; the HDF5 source is unchanged.

Textures are 8-bit grayscale JPEGs at quality 99, encoded with the same Pillow
defaults used by E2CC's own `RenderUint8ToImages` weather operation. JPEG is
required because E2CC release 1.1.0 routes timestamped image sequences through
its JPEG-only dynamic-texture decoder; PNG sequences produce loader errors.

For the non-mosaic `latlong` projection, every timestamp in `sources` maps to a
single path string. One-item path lists are reserved for tiled or mosaic
projections and are rejected by the E2CC release 1.1.0 loader.
