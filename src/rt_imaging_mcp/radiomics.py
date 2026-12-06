"""
- Intensity discretisation: Fixed Bin Size (FBS) and Fixed Bin Number (FBN).
- First-order statistics (18 IBSI features).
- 3D merged Grey-Level Co-occurrence Matrix (GLCM, 26-connectivity, distance 1, 18 features).
- 3D merged Grey-Level Run-Length Matrix (GLRLM, 13 directions, 16 features).
"""

from __future__ import annotations

import math

import numpy as np
from numpy.typing import NDArray

from rt_imaging_mcp.security.errors import InvalidParameterError, NoStructureVoxelsError

_EPS = 1e-12

# 13 unique positive directions in 3D (26-connectivity, Chebyshev distance 1).
_DIRECTIONS_3D: tuple[tuple[int, int, int], ...] = (
    (0, 0, 1),
    (0, 1, 0),
    (1, 0, 0),
    (0, 1, 1),
    (0, 1, -1),
    (1, 0, 1),
    (1, 0, -1),
    (1, 1, 0),
    (1, -1, 0),
    (1, 1, 1),
    (1, 1, -1),
    (1, -1, 1),
    (1, -1, -1),
)


def discretise_values(
    values: NDArray[np.float64],
    *,
    bin_width: float | None = None,
    bin_origin: float | None = None,
    bin_count: int | None = None,
    value_min: float | None = None,
    value_max: float | None = None,
) -> tuple[NDArray[np.int64], int]:
    """Discretise continuous intensities into 1-based integer bin indices ``1..Ng``.

    Exactly one of ``bin_width`` (Fixed Bin Size) or ``bin_count`` (Fixed Bin Number) must be set.
    """
    if (bin_width is None) == (bin_count is None):
        raise InvalidParameterError()
    if values.size == 0:
        raise NoStructureVoxelsError()

    if bin_width is not None:
        if not math.isfinite(bin_width) or bin_width <= 0.0:
            raise InvalidParameterError()
        origin = float(np.min(values)) if bin_origin is None else float(bin_origin)
        if not math.isfinite(origin):
            raise InvalidParameterError()
        bins = np.floor((values - origin) / bin_width).astype(np.int64) + 1
        bins = np.maximum(bins, 1)
        return bins, int(np.max(bins))

    assert bin_count is not None
    if isinstance(bin_count, bool) or not isinstance(bin_count, int) or not 2 <= bin_count <= 256:
        raise InvalidParameterError()
    low = float(np.min(values)) if value_min is None else float(value_min)
    high = float(np.max(values)) if value_max is None else float(value_max)
    span = high - low
    if span <= 0.0:
        return np.ones(values.shape, dtype=np.int64), 1
    scaled = np.floor((values - low) / (span / bin_count)).astype(np.int64) + 1
    bins = np.clip(scaled, 1, bin_count)
    return bins, bin_count


def extract_first_order(
    values: NDArray[np.float64],
    *,
    voxel_volume_mm3: float,
    bin_width: float | None = 25.0,
    bin_origin: float | None = None,
    bin_count: int | None = None,
) -> dict[str, float]:
    """Compute the 18 IBSI first-order intensity features for 1D ROI voxel values."""
    arr = np.asarray(values, dtype=np.float64).ravel()
    if arr.size == 0:
        raise NoStructureVoxelsError()

    mean = float(np.mean(arr))
    centered = arr - mean
    variance = float(np.mean(centered**2))
    std = math.sqrt(variance)

    if std > _EPS:
        skewness = float(np.mean(centered**3) / (std**3))
        kurtosis = float(np.mean(centered**4) / (std**4) - 3.0)
    else:
        skewness = 0.0
        kurtosis = 0.0

    p10, p25, median, p75, p90 = (
        float(v) for v in np.percentile(arr, [10.0, 25.0, 50.0, 75.0, 90.0])
    )
    minimum = float(np.min(arr))
    maximum = float(np.max(arr))
    mad = float(np.mean(np.abs(centered)))

    robust_subset = arr[(arr >= p10) & (arr <= p90)]
    if robust_subset.size > 0:
        rmad = float(np.mean(np.abs(robust_subset - float(np.mean(robust_subset)))))
    else:
        rmad = 0.0

    energy = float(np.sum(arr**2))
    total_energy = energy * float(voxel_volume_mm3)
    rms = math.sqrt(energy / arr.size)

    bins, _ = discretise_values(
        arr, bin_width=bin_width, bin_origin=bin_origin, bin_count=bin_count
    )
    counts = np.bincount(bins)[1:]
    probs = counts[counts > 0].astype(np.float64) / arr.size
    entropy = float(-np.sum(probs * np.log2(probs)))
    uniformity = float(np.sum(probs**2))

    return {
        "mean": round(mean, 6),
        "variance": round(variance, 6),
        "skewness": round(skewness, 6),
        "kurtosis": round(kurtosis, 6),
        "median": round(median, 6),
        "minimum": round(minimum, 6),
        "maximum": round(maximum, 6),
        "percentile_10": round(p10, 6),
        "percentile_90": round(p90, 6),
        "interquartile_range": round(p75 - p25, 6),
        "range": round(maximum - minimum, 6),
        "mean_absolute_deviation": round(mad, 6),
        "robust_mean_absolute_deviation": round(rmad, 6),
        "root_mean_square": round(rms, 6),
        "energy": round(energy, 6),
        "total_energy": round(total_energy, 6),
        "entropy": round(entropy, 6),
        "uniformity": round(uniformity, 6),
    }


def _discretise_volume(
    image: NDArray[np.float64],
    mask: NDArray[np.bool_],
    *,
    bin_width: float | None,
    bin_origin: float | None,
    bin_count: int | None,
) -> tuple[NDArray[np.int64], int]:
    """Crop to mask bounding box and discretise foreground voxels into ``1..Ng`` (0 = outside)."""
    if image.shape != mask.shape or image.ndim != 3:
        raise InvalidParameterError()
    coords = np.argwhere(mask)
    if coords.size == 0:
        raise NoStructureVoxelsError()

    low = coords.min(axis=0)
    high = coords.max(axis=0) + 1
    cropped_img = np.asarray(
        image[low[0] : high[0], low[1] : high[1], low[2] : high[2]], dtype=np.float64
    )
    cropped_mask = mask[low[0] : high[0], low[1] : high[1], low[2] : high[2]]

    fg_values = cropped_img[cropped_mask]
    origin = (
        float(np.min(fg_values)) if (bin_width is not None and bin_origin is None) else bin_origin
    )
    fg_bins, n_grey = discretise_values(
        fg_values,
        bin_width=bin_width,
        bin_origin=origin,
        bin_count=bin_count,
        value_min=float(np.min(fg_values)),
        value_max=float(np.max(fg_values)),
    )
    binned = np.zeros(cropped_img.shape, dtype=np.int64)
    binned[cropped_mask] = fg_bins
    return binned, n_grey


def extract_glcm_3d(
    image: NDArray[np.float64],
    mask: NDArray[np.bool_],
    *,
    bin_width: float | None = 25.0,
    bin_origin: float | None = None,
    bin_count: int | None = None,
) -> dict[str, float]:
    """Compute the 18 IBSI 3D merged GLCM features (26-connectivity, distance 1, symmetric)."""
    binned, n_grey = _discretise_volume(
        image, mask, bin_width=bin_width, bin_origin=bin_origin, bin_count=bin_count
    )
    sz, sy, sx = binned.shape
    cooc = np.zeros((n_grey, n_grey), dtype=np.float64)

    for dz, dy, dx in _DIRECTIONS_3D:
        z0_s, z0_e = max(0, -dz), min(sz, sz - dz)
        y0_s, y0_e = max(0, -dy), min(sy, sy - dy)
        x0_s, x0_e = max(0, -dx), min(sx, sx - dx)
        if z0_e <= z0_s or y0_e <= y0_s or x0_e <= x0_s:
            continue

        a = binned[z0_s:z0_e, y0_s:y0_e, x0_s:x0_e]
        b = binned[z0_s + dz : z0_e + dz, y0_s + dy : y0_e + dy, x0_s + dx : x0_e + dx]
        valid = (a > 0) & (b > 0)
        if not np.any(valid):
            continue

        ia = a[valid] - 1
        ib = b[valid] - 1
        np.add.at(cooc, (ia, ib), 1.0)
        np.add.at(cooc, (ib, ia), 1.0)

    total = float(cooc.sum())
    if total <= 0.0:
        return dict.fromkeys(
            (
                "joint_maximum",
                "joint_average",
                "joint_variance",
                "joint_entropy",
                "difference_average",
                "difference_variance",
                "difference_entropy",
                "sum_average",
                "sum_variance",
                "sum_entropy",
                "angular_second_moment",
                "contrast",
                "dissimilarity",
                "inverse_difference",
                "inverse_difference_moment",
                "inverse_variance",
                "correlation",
                "autocorrelation",
            ),
            0.0,
        )

    p = cooc / total
    levels = np.arange(1, n_grey + 1, dtype=np.float64)
    ii, jj = np.meshgrid(levels, levels, indexing="ij")

    px = p.sum(axis=1)
    mu_x = float(np.sum(levels * px))
    var_x = float(np.sum(((levels - mu_x) ** 2) * px))
    std_x = math.sqrt(var_x)

    joint_max = float(np.max(p))
    joint_avg = float(np.sum(ii * p))
    joint_var = float(np.sum(((ii - joint_avg) ** 2) * p))
    nz = p[p > 0]
    joint_ent = float(-np.sum(nz * np.log2(nz)))

    diff = np.abs(ii - jj)
    k_diff = np.arange(n_grey, dtype=np.float64)
    p_x_minus_y = np.bincount(diff.astype(np.int64).ravel(), weights=p.ravel(), minlength=n_grey)
    diff_avg = float(np.sum(k_diff * p_x_minus_y))
    diff_var = float(np.sum(((k_diff - diff_avg) ** 2) * p_x_minus_y))
    nz_diff = p_x_minus_y[p_x_minus_y > 0]
    diff_ent = float(-np.sum(nz_diff * np.log2(nz_diff)))

    sum_idx = (ii + jj).astype(np.int64) - 2
    k_sum = np.arange(2, 2 * n_grey + 1, dtype=np.float64)
    p_x_plus_y = np.bincount(sum_idx.ravel(), weights=p.ravel(), minlength=2 * n_grey - 1)
    sum_avg = float(np.sum(k_sum * p_x_plus_y))
    sum_var = float(np.sum(((k_sum - sum_avg) ** 2) * p_x_plus_y))
    nz_sum = p_x_plus_y[p_x_plus_y > 0]
    sum_ent = float(-np.sum(nz_sum * np.log2(nz_sum)))

    asm = float(np.sum(p**2))
    contrast = float(np.sum((diff**2) * p))
    dissimilarity = float(np.sum(diff * p))
    inv_diff = float(np.sum(p / (1.0 + diff)))
    inv_diff_mom = float(np.sum(p / (1.0 + diff**2)))

    off_diag = ii != jj
    inv_var = float(np.sum(p[off_diag] / (diff[off_diag] ** 2)))
    correlation = float(np.sum((ii - mu_x) * (jj - mu_x) * p) / var_x) if std_x > _EPS else 1.0
    autocorrelation = float(np.sum(ii * jj * p))

    return {
        "joint_maximum": round(joint_max, 6),
        "joint_average": round(joint_avg, 6),
        "joint_variance": round(joint_var, 6),
        "joint_entropy": round(joint_ent, 6),
        "difference_average": round(diff_avg, 6),
        "difference_variance": round(diff_var, 6),
        "difference_entropy": round(diff_ent, 6),
        "sum_average": round(sum_avg, 6),
        "sum_variance": round(sum_var, 6),
        "sum_entropy": round(sum_ent, 6),
        "angular_second_moment": round(asm, 6),
        "contrast": round(contrast, 6),
        "dissimilarity": round(dissimilarity, 6),
        "inverse_difference": round(inv_diff, 6),
        "inverse_difference_moment": round(inv_diff_mom, 6),
        "inverse_variance": round(inv_var, 6),
        "correlation": round(correlation, 6),
        "autocorrelation": round(autocorrelation, 6),
    }


def _accumulate_runs_1d(line: NDArray[np.int64], runs: list[tuple[int, int]]) -> None:
    """Append ``(grey_level, run_length)`` pairs for positive runs along a 1D integer array."""
    if line.size == 0:
        return
    changes = np.flatnonzero(line[1:] != line[:-1]) + 1
    starts = np.r_[0, changes]
    ends = np.r_[changes, line.size]
    values = line[starts]
    lengths = ends - starts
    for val, length in zip(values.tolist(), lengths.tolist(), strict=True):
        if val > 0:
            runs.append((val, length))


def _glrlm_entry_points(
    sz: int, sy: int, sx: int, dz: int, dy: int, dx: int
) -> list[tuple[int, int, int]]:
    """Return boundary voxels where rays along (dz, dy, dx) enter the bounding box."""
    points: list[tuple[int, int, int]] = []
    z_start, z_end = 0, sz
    if dz > 0:
        for y in range(sy):
            for x in range(sx):
                points.append((0, y, x))
        z_start = 1
    elif dz < 0:
        for y in range(sy):
            for x in range(sx):
                points.append((sz - 1, y, x))
        z_end = sz - 1

    y_start, y_end = 0, sy
    if dy > 0:
        for z in range(z_start, z_end):
            for x in range(sx):
                points.append((z, 0, x))
        y_start = 1
    elif dy < 0:
        for z in range(z_start, z_end):
            for x in range(sx):
                points.append((z, sy - 1, x))
        y_end = sy - 1

    if dx > 0:
        for z in range(z_start, z_end):
            for y in range(y_start, y_end):
                points.append((z, y, 0))
    elif dx < 0:
        for z in range(z_start, z_end):
            for y in range(y_start, y_end):
                points.append((z, y, sx - 1))

    return points


def extract_glrlm_3d(
    image: NDArray[np.float64],
    mask: NDArray[np.bool_],
    *,
    bin_width: float | None = 25.0,
    bin_origin: float | None = None,
    bin_count: int | None = None,
) -> dict[str, float]:
    """Compute the 16 IBSI 3D merged GLRLM features across all 13 3D directions."""
    binned, n_grey = _discretise_volume(
        image, mask, bin_width=bin_width, bin_origin=bin_origin, bin_count=bin_count
    )
    sz, sy, sx = binned.shape
    runs: list[tuple[int, int]] = []
    # Axes with zero step never bound the line; use a sentinel larger than any grid extent.
    unbounded = max(sz, sy, sx) + 1

    for dz, dy, dx in _DIRECTIONS_3D:
        # Enumerate every starting voxel on the entry boundary faces for direction (dz, dy, dx).
        for z in range(sz):
            for y in range(sy):
                for x in range(sx):
                    pz, py, px = z - dz, y - dy, x - dx
                    if 0 <= pz < sz and 0 <= py < sy and 0 <= px < sx:
                        continue
                    steps_z = (
                        (sz - 1 - z) // dz if dz > 0 else (z // (-dz) if dz < 0 else unbounded)
                    )
                    steps_y = (
                        (sy - 1 - y) // dy if dy > 0 else (y // (-dy) if dy < 0 else unbounded)
                    )
                    steps_x = (
                        (sx - 1 - x) // dx if dx > 0 else (x // (-dx) if dx < 0 else unbounded)
                    )
                    n_steps = min(steps_z, steps_y, steps_x) + 1
                    idx = np.arange(n_steps)
                    line = binned[z + idx * dz, y + idx * dy, x + idx * dx]
                    _accumulate_runs_1d(line, runs)

    n_voxels = float(np.count_nonzero(binned))
    if not runs or n_voxels <= 0.0:
        return dict.fromkeys(
            (
                "short_runs_emphasis",
                "long_runs_emphasis",
                "low_grey_level_run_emphasis",
                "high_grey_level_run_emphasis",
                "short_run_low_grey_level_emphasis",
                "short_run_high_grey_level_emphasis",
                "long_run_low_grey_level_emphasis",
                "long_run_high_grey_level_emphasis",
                "grey_level_non_uniformity",
                "grey_level_non_uniformity_normalised",
                "run_length_non_uniformity",
                "run_length_non_uniformity_normalised",
                "run_percentage",
                "grey_level_variance",
                "run_length_variance",
                "run_entropy",
            ),
            0.0,
        )

    max_len = max(length for _, length in runs)
    rlm = np.zeros((n_grey, max_len), dtype=np.float64)
    grey_arr = np.array([g - 1 for g, _ in runs], dtype=np.int64)
    len_arr = np.array([r - 1 for _, r in runs], dtype=np.int64)
    np.add.at(rlm, (grey_arr, len_arr), 1.0)

    n_runs = float(rlm.sum())
    p = rlm / n_runs
    ii, jj = np.meshgrid(
        np.arange(1, n_grey + 1, dtype=np.float64),
        np.arange(1, max_len + 1, dtype=np.float64),
        indexing="ij",
    )

    sre = float(np.sum(p / (jj**2)))
    lre = float(np.sum(p * (jj**2)))
    lgre = float(np.sum(p / (ii**2)))
    hgre = float(np.sum(p * (ii**2)))
    srlge = float(np.sum(p / ((ii**2) * (jj**2))))
    srhge = float(np.sum(p * (ii**2) / (jj**2)))
    lrlge = float(np.sum(p * (jj**2) / (ii**2)))
    lrhge = float(np.sum(p * (ii**2) * (jj**2)))

    marginal_g = rlm.sum(axis=1)
    marginal_r = rlm.sum(axis=0)
    gln = float(np.sum(marginal_g**2) / n_runs)
    gln_norm = float(np.sum((marginal_g / n_runs) ** 2))
    rln = float(np.sum(marginal_r**2) / n_runs)
    rln_norm = float(np.sum((marginal_r / n_runs) ** 2))

    # 13 directions merged -> average run percentage across the 13 directions.
    rp = n_runs / (n_voxels * len(_DIRECTIONS_3D))

    mu_i = float(np.sum(ii * p))
    mu_j = float(np.sum(jj * p))
    glv = float(np.sum(((ii - mu_i) ** 2) * p))
    rlv = float(np.sum(((jj - mu_j) ** 2) * p))
    nz = p[p > 0]
    run_ent = float(-np.sum(nz * np.log2(nz)))

    return {
        "short_runs_emphasis": round(sre, 6),
        "long_runs_emphasis": round(lre, 6),
        "low_grey_level_run_emphasis": round(lgre, 6),
        "high_grey_level_run_emphasis": round(hgre, 6),
        "short_run_low_grey_level_emphasis": round(srlge, 6),
        "short_run_high_grey_level_emphasis": round(srhge, 6),
        "long_run_low_grey_level_emphasis": round(lrlge, 6),
        "long_run_high_grey_level_emphasis": round(lrhge, 6),
        "grey_level_non_uniformity": round(gln, 6),
        "grey_level_non_uniformity_normalised": round(gln_norm, 6),
        "run_length_non_uniformity": round(rln, 6),
        "run_length_non_uniformity_normalised": round(rln_norm, 6),
        "run_percentage": round(rp, 6),
        "grey_level_variance": round(glv, 6),
        "run_length_variance": round(rlv, 6),
        "run_entropy": round(run_ent, 6),
    }
