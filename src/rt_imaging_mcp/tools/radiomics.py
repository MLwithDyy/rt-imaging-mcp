"""Radiomics feature extraction tool (IBSI Phase 1 validated, pure NumPy).

Combines an RTSTRUCT file with either:
- a directory containing a single 3D DICOM image series (e.g. CT), or
- a 3D NIfTI image file (.nii / .nii.gz).

Returns standardised/redacted ROI metadata and numeric feature dictionaries only
(rules R10, R11, R13). No raw pixel arrays, histograms, UIDs, or absolute paths
are ever returned.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import nibabel as nib
import numpy as np
from numpy.typing import NDArray

from rt_imaging_mcp.config import Config
from rt_imaging_mcp.dvh import slice_contributions
from rt_imaging_mcp.geometry import polygon_mask, polygon_work
from rt_imaging_mcp.radiomics import (
    extract_first_order,
    extract_glcm_3d,
    extract_glrlm_3d,
)
from rt_imaging_mcp.security.errors import (
    FileTooLargeError,
    FrameOfReferenceError,
    InvalidParameterError,
    NoStructureVoxelsError,
    NotDicomError,
    NotImageSeriesError,
    NotNiftiError,
    RtImagingMcpError,
    UnsupportedGridError,
    WorkLimitError,
)
from rt_imaging_mcp.security.paths import resolve_in_root, walk_files
from rt_imaging_mcp.security.roi_names import standardize_roi_name
from rt_imaging_mcp.tools.dicom import has_dicom_preamble, read_header
from rt_imaging_mcp.tools.rt_common import number, read_with_pixels
from rt_imaging_mcp.tools.rt_dvh import MAX_RASTER_WORK, _load_structure

MAX_IMAGE_VOXELS = 67_108_864  # e.g. 512 x 512 x 256
MAX_BIN_WIDTH = 10_000.0
MIN_BIN_COUNT = 2
MAX_BIN_COUNT = 256

_SUPPORTED_FEATURE_CLASSES = frozenset({"first_order", "glcm", "glrlm"})
_DEFAULT_FEATURE_CLASSES = ("first_order", "glcm", "glrlm")

METHOD_NOTES = (
    "pure-NumPy implementation validated against IBSI Phase 1 reference phantom",
    "3D merged GLCM (26-connectivity, distance 1, symmetric) and GLRLM (13 directions)",
    "research use only; not a medical device",
)


def _validate_feature_classes(feature_classes: list[str] | None) -> list[str]:
    if feature_classes is None:
        return list(_DEFAULT_FEATURE_CLASSES)
    if not isinstance(feature_classes, list | tuple) or len(feature_classes) == 0:
        raise InvalidParameterError()
    selected: list[str] = []
    for item in feature_classes:
        if not isinstance(item, str):
            raise InvalidParameterError()
        key = item.strip().lower()
        if key not in _SUPPORTED_FEATURE_CLASSES:
            raise InvalidParameterError()
        if key not in selected:
            selected.append(key)
    return selected


def _validate_discretisation(
    bin_width: float | None,
    bin_count: int | None,
) -> tuple[float | None, int | None]:
    if bin_width is None and bin_count is None:
        return 25.0, None
    if bin_width is not None and bin_count is not None:
        raise InvalidParameterError()

    if bin_width is not None:
        if isinstance(bin_width, bool | str | bytes):
            raise InvalidParameterError()
        parsed_width = number(bin_width)
        if parsed_width is None or parsed_width <= 0.0 or parsed_width > MAX_BIN_WIDTH:
            raise InvalidParameterError()
        return parsed_width, None

    assert bin_count is not None
    if (
        isinstance(bin_count, bool)
        or not isinstance(bin_count, int)
        or not MIN_BIN_COUNT <= bin_count <= MAX_BIN_COUNT
    ):
        raise InvalidParameterError()
    return None, bin_count


_VolumeGrid = tuple[
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
    NDArray[np.float64],
    tuple[float, float, float],
]


def _load_dicom_series_volume(
    config: Config,
    series_dir: Path,
    struct_frame: str,
) -> _VolumeGrid:
    """Load an axial 3D DICOM image series into ``(volume_zyx, xs, ys, zs, spacing_zyx)``."""
    walk = walk_files(series_dir, config.root, max_depth=0, max_files=config.max_files)
    if walk.truncated:
        raise WorkLimitError()

    slice_entries: list[tuple[float, str, Path]] = []
    series_uid: str | None = None
    frame_uid: str | None = None
    rows: int | None = None
    columns: int | None = None
    row_spacing: float | None = None
    col_spacing: float | None = None
    origin_xy: tuple[float, float] | None = None

    for candidate in walk.files:
        if candidate.stat().st_size > config.max_file_bytes:
            raise FileTooLargeError()
        if not has_dicom_preamble(candidate):
            continue
        try:
            header = read_header(candidate)
        except RtImagingMcpError:
            continue

        modality = str(header.get("Modality") or "").strip().upper()
        if modality in {"RTSTRUCT", "RTDOSE", "RTPLAN", "RTIMAGE", "SEG"}:
            continue

        s_uid = str(header.get("SeriesInstanceUID") or "").strip()
        if not s_uid:
            continue
        if series_uid is None:
            series_uid = s_uid
        elif s_uid != series_uid:
            # Directory contains multiple series; require pointing to a single-series folder.
            raise NotImageSeriesError()

        f_uid = str(header.get("FrameOfReferenceUID") or "").strip()
        if frame_uid is None:
            frame_uid = f_uid
        elif f_uid != frame_uid:
            raise FrameOfReferenceError()

        try:
            orientation = np.asarray(header.ImageOrientationPatient, dtype=float)
            position = np.asarray(header.ImagePositionPatient, dtype=float)
            r_sp = number(header.PixelSpacing[0])
            c_sp = number(header.PixelSpacing[1])
            r_cnt = int(header.Rows)
            c_cnt = int(header.Columns)
        except Exception:
            raise UnsupportedGridError() from None

        if (
            orientation.shape != (6,)
            or not np.allclose(orientation, [1, 0, 0, 0, 1, 0], atol=1e-4)
            or position.shape != (3,)
            or not np.all(np.isfinite(position))
            or r_sp is None
            or c_sp is None
            or r_sp <= 0.0
            or c_sp <= 0.0
            or r_cnt < 1
            or c_cnt < 1
        ):
            raise UnsupportedGridError()

        if rows is None:
            rows, columns = r_cnt, c_cnt
            row_spacing, col_spacing = r_sp, c_sp
            origin_xy = (float(position[0]), float(position[1]))
        else:
            if (r_cnt, c_cnt) != (rows, columns):
                raise UnsupportedGridError()
            assert row_spacing is not None and col_spacing is not None and origin_xy is not None
            if not (
                math.isclose(r_sp, row_spacing, rel_tol=1e-4, abs_tol=1e-4)
                and math.isclose(c_sp, col_spacing, rel_tol=1e-4, abs_tol=1e-4)
                and math.isclose(float(position[0]), origin_xy[0], abs_tol=1e-3)
                and math.isclose(float(position[1]), origin_xy[1], abs_tol=1e-3)
            ):
                raise UnsupportedGridError()

        sop_uid = str(header.get("SOPInstanceUID") or candidate.name)
        slice_entries.append((float(position[2]), sop_uid, candidate))

    if len(slice_entries) < 2 or rows is None or columns is None:
        raise NotImageSeriesError()
    assert row_spacing is not None and col_spacing is not None and origin_xy is not None

    if not struct_frame or not frame_uid or struct_frame != frame_uid:
        raise FrameOfReferenceError()

    slice_entries.sort(key=lambda item: (item[0], item[1]))
    zs = np.array([item[0] for item in slice_entries], dtype=np.float64)
    steps = np.diff(zs)
    thickness = float(np.median(steps))
    if thickness <= 0.0 or not np.allclose(steps, thickness, rtol=1e-3, atol=1e-3):
        raise UnsupportedGridError()

    frames = len(slice_entries)
    if frames * rows * columns > MAX_IMAGE_VOXELS:
        raise WorkLimitError()

    volume = np.empty((frames, rows, columns), dtype=np.float64)
    for idx, (_, _, slice_path) in enumerate(slice_entries):
        ds = read_with_pixels(slice_path)
        try:
            pixels = np.asarray(ds.pixel_array, dtype=np.float64)
            if pixels.shape != (rows, columns):
                raise UnsupportedGridError()
            slope = number(ds.get("RescaleSlope"))
            intercept = number(ds.get("RescaleIntercept"))
            if slope is not None:
                pixels = pixels * slope
            if intercept is not None:
                pixels = pixels + intercept
            volume[idx] = pixels
        except RtImagingMcpError:
            raise
        except Exception:
            raise NotDicomError() from None

    xs = origin_xy[0] + np.arange(columns, dtype=np.float64) * col_spacing
    ys = origin_xy[1] + np.arange(rows, dtype=np.float64) * row_spacing
    return volume, xs, ys, zs, (thickness, row_spacing, col_spacing)


def _load_nifti_volume(
    config: Config,
    nifti_path: Path,
) -> _VolumeGrid:
    """Load a 3D NIfTI image into ``(volume_zyx, xs, ys, zs, spacing_zyx)`` in LPS mm."""
    if nifti_path.stat().st_size > config.max_file_bytes:
        raise FileTooLargeError()

    try:
        image = nib.load(str(nifti_path))
        if not isinstance(image, nib.Nifti1Image | nib.Nifti2Image):
            raise NotNiftiError()
        if len(image.shape) != 3:
            raise UnsupportedGridError()

        # Reorient to LPS+ so voxel coordinates match DICOM patient coordinates (x=L, y=P, z=S).
        orientations: Any = nib.orientations
        lps_ornt = orientations.axcodes2ornt(("L", "P", "S"))
        cur_ornt = orientations.io_orientation(image.affine)
        transform = orientations.ornt_transform(cur_ornt, lps_ornt)
        raw_image: Any = image
        reoriented = raw_image.as_reoriented(transform)

        nx, ny, nz = (int(dim) for dim in reoriented.shape)
        if nx < 1 or ny < 1 or nz < 2:
            raise UnsupportedGridError()
        if nx * ny * nz > MAX_IMAGE_VOXELS:
            raise WorkLimitError()

        affine = np.asarray(reoriented.affine, dtype=np.float64)
        step_x = float(affine[0, 0])
        step_y = float(affine[1, 1])
        step_z = float(affine[2, 2])
        col_spacing = abs(step_x)
        row_spacing = abs(step_y)
        thickness = abs(step_z)
        expected_diag = np.diag([col_spacing, row_spacing, thickness])
        if (
            col_spacing <= 0.0
            or row_spacing <= 0.0
            or thickness <= 0.0
            or not np.allclose(np.abs(affine[:3, :3]), expected_diag, atol=1e-3)
        ):
            raise UnsupportedGridError()

        data_xyz = np.asarray(reoriented.get_fdata(dtype=np.float64))
        if not np.all(np.isfinite(data_xyz)):
            raise UnsupportedGridError()
        # Transpose (x, y, z) -> (z, y, x) to match DICOM volume layout.
        volume_zyx = np.transpose(data_xyz, (2, 1, 0)).copy()

        xs = float(affine[0, 3]) + np.arange(nx, dtype=np.float64) * step_x
        ys = float(affine[1, 3]) + np.arange(ny, dtype=np.float64) * step_y
        zs = float(affine[2, 3]) + np.arange(nz, dtype=np.float64) * step_z

        if step_z < 0.0:
            zs = zs[::-1]
            volume_zyx = volume_zyx[::-1, :, :]
        if step_y < 0.0:
            ys = ys[::-1]
            volume_zyx = volume_zyx[:, ::-1, :]
        if step_x < 0.0:
            xs = xs[::-1]
            volume_zyx = volume_zyx[:, :, ::-1]

        return volume_zyx, xs, ys, zs, (thickness, row_spacing, col_spacing)
    except RtImagingMcpError:
        raise
    except Exception:
        raise NotNiftiError() from None


def radiomics_extract_features(
    config: Config,
    image_path: str,
    struct_path: str,
    roi_number: int,
    bin_width: float | None = None,
    bin_count: int | None = None,
    feature_classes: list[str] | None = None,
) -> dict[str, Any]:
    """Extract IBSI-validated 3D radiomics features for one structure on a CT/NIfTI volume."""
    if (
        isinstance(roi_number, bool)
        or not isinstance(roi_number, int)
        or not 0 <= roi_number < 2**31
    ):
        raise InvalidParameterError()

    selected_classes = _validate_feature_classes(feature_classes)
    valid_width, valid_count = _validate_discretisation(bin_width, bin_count)

    slices, definition, struct_frame = _load_structure(config, struct_path, roi_number)
    resolved_image = resolve_in_root(config.root, image_path, kind="any")

    if resolved_image.is_dir():
        source_kind = "dicom_series"
        volume, xs, ys, zs, (thickness, row_spacing, col_spacing) = _load_dicom_series_volume(
            config, resolved_image, struct_frame
        )
    elif resolved_image.is_file():
        source_kind = "nifti"
        volume, xs, ys, zs, (thickness, row_spacing, col_spacing) = _load_nifti_volume(
            config, resolved_image
        )
    else:
        raise NotImageSeriesError()

    contour_z = sorted(slices)
    contour_thickness = float(np.median(np.diff(contour_z))) if len(contour_z) >= 2 else thickness
    contributions = slice_contributions(zs.tolist(), thickness, contour_z, contour_thickness)

    used = sorted({index for entries in contributions for index, _ in entries})
    work = sum(
        polygon_work(xs, ys, polygon) for index in used for polygon in slices[contour_z[index]]
    )
    if work > MAX_RASTER_WORK:
        raise WorkLimitError()

    rows, columns = len(ys), len(xs)
    frames = len(zs)
    slice_masks: dict[int, NDArray[np.bool_]] = {}
    for index in used:
        mask_2d = np.zeros((rows, columns), dtype=bool)
        for polygon in slices[contour_z[index]]:
            mask_2d ^= polygon_mask(xs, ys, polygon)
        slice_masks[index] = mask_2d

    mask_3d = np.zeros((frames, rows, columns), dtype=bool)
    for frame, entries in enumerate(contributions):
        if not entries:
            continue
        weight_map = np.zeros((rows, columns), dtype=np.float64)
        for slice_index, weight in entries:
            weight_map += weight * slice_masks[slice_index]
        # Include voxels whose slab overlap with the structure is >= 50%.
        mask_3d[frame] = weight_map >= 0.5

    voxel_count = int(np.count_nonzero(mask_3d))
    if voxel_count == 0:
        raise NoStructureVoxelsError()

    voxel_volume_mm3 = col_spacing * row_spacing * thickness
    roi_values = volume[mask_3d]

    features: dict[str, dict[str, float]] = {}
    if "first_order" in selected_classes:
        features["first_order"] = extract_first_order(
            roi_values,
            voxel_volume_mm3=voxel_volume_mm3,
            bin_width=valid_width,
            bin_count=valid_count,
        )
    if "glcm" in selected_classes:
        features["glcm"] = extract_glcm_3d(
            volume,
            mask_3d,
            bin_width=valid_width,
            bin_count=valid_count,
        )
    if "glrlm" in selected_classes:
        features["glrlm"] = extract_glrlm_3d(
            volume,
            mask_3d,
            bin_width=valid_width,
            bin_count=valid_count,
        )

    discretisation_info: dict[str, Any] = (
        {"method": "fixed_bin_size", "bin_width": valid_width}
        if valid_width is not None
        else {"method": "fixed_bin_number", "bin_count": valid_count}
    )

    name = standardize_roi_name(definition.get("ROIName"), config.extra_roi_names)
    method_notes = list(METHOD_NOTES)
    if source_kind == "nifti":
        method_notes.append(
            "NIfTI input assumes shared LPS+ physical coordinates with RTSTRUCT; "
            "DICOM FrameOfReferenceUID is not verified for NIfTI volumes."
        )

    return {
        "roi_number": roi_number,
        "name": name,
        "name_redacted": name is None,
        "image_source": source_kind,
        "voxel_count": voxel_count,
        "volume_cm3": round(voxel_count * voxel_volume_mm3 / 1000.0, 3),
        "voxel_size_mm": {
            "row": round(row_spacing, 4),
            "column": round(col_spacing, 4),
            "slice": round(thickness, 4),
        },
        "discretisation": discretisation_info,
        "features": features,
        "method_notes": method_notes,
    }
