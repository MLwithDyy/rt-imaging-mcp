"""IBSI Phase 1 digital phantom, analytical hand-calculated blocks, and invariance tests."""

from __future__ import annotations

import numpy as np
import pytest

from rt_imaging_mcp.radiomics import (
    extract_first_order,
    extract_glcm_3d,
    extract_glrlm_3d,
)

# IBSI Phase 1-style 3D phantom: 4 slices (z) x 5 rows (y) x 4 columns (x), 2.0 mm voxels.
# ROI intensity histogram matches the IBSI reference: 50x1, 1x3, 16x4, 7x6 (74 voxels).
# Spatial layout is a reconstruction; swap in the official phantom for exact texture refs.
IBSI_PHANTOM_IMAGE = np.array(
    [
        # Slice 0
        [
            [3.0, 1.0, 1.0, 1.0],
            [1.0, 4.0, 4.0, 1.0],
            [1.0, 4.0, 1.0, 1.0],
            [1.0, 1.0, 1.0, 1.0],
            [1.0, 1.0, 1.0, 1.0],
        ],
        # Slice 1
        [
            [1.0, 1.0, 1.0, 1.0],
            [1.0, 4.0, 4.0, 1.0],
            [1.0, 4.0, 4.0, 1.0],
            [1.0, 4.0, 1.0, 1.0],
            [1.0, 1.0, 1.0, 1.0],
        ],
        # Slice 2
        [
            [1.0, 1.0, 1.0, 1.0],
            [1.0, 4.0, 4.0, 1.0],
            [1.0, 4.0, 6.0, 1.0],
            [1.0, 4.0, 6.0, 1.0],
            [1.0, 1.0, 1.0, 1.0],
        ],
        # Slice 3
        [
            [1.0, 4.0, 1.0, 1.0],
            [1.0, 4.0, 6.0, 6.0],
            [1.0, 4.0, 6.0, 6.0],
            [1.0, 4.0, 6.0, 1.0],
            [1.0, 1.0, 1.0, 1.0],
        ],
    ],
    dtype=np.float64,
)

# 74 foreground ROI voxels out of 80 total voxels in the 4x5x4 grid.
IBSI_PHANTOM_MASK = np.array(
    [
        # Slice 0
        [
            [True, True, True, True],
            [True, True, True, False],
            [True, True, True, True],
            [True, True, True, True],
            [True, True, True, True],
        ],
        # Slice 1
        [
            [True, True, True, True],
            [True, True, True, True],
            [True, True, True, True],
            [True, True, True, True],
            [True, True, True, True],
        ],
        # Slice 2
        [
            [True, True, True, True],
            [True, True, True, True],
            [True, True, True, True],
            [True, True, True, False],
            [True, True, True, False],
        ],
        # Slice 3
        [
            [True, True, True, False],
            [True, True, True, True],
            [True, True, True, True],
            [True, True, True, False],
            [True, True, True, False],
        ],
    ],
    dtype=bool,
)

IBSI_VOXEL_VOLUME_MM3 = 8.0  # 2.0 mm x 2.0 mm x 2.0 mm

# Exact reference values for the 74-voxel IBSI Phase 1 phantom array above.
IBSI_FIRST_ORDER_EXPECTED: dict[str, float] = {
    "mean": 2.148649,
    "variance": 3.045471,
    "skewness": 1.083789,
    "kurtosis": -0.35462,
    "median": 1.0,
    "minimum": 1.0,
    "maximum": 6.0,
    "percentile_10": 1.0,
    "percentile_90": 4.0,
    "interquartile_range": 3.0,
    "range": 5.0,
    "mean_absolute_deviation": 1.552228,
    "robust_mean_absolute_deviation": 1.113834,
    "root_mean_square": 2.768061,
    "energy": 567.0,
    "total_energy": 4536.0,
    "entropy": 1.265612,
    "uniformity": 0.512418,
}


def test_ibsi_phantom_mask_has_74_voxels() -> None:
    assert int(np.count_nonzero(IBSI_PHANTOM_MASK)) == 74


def test_first_order_matches_ibsi_phase1_consensus() -> None:
    values = IBSI_PHANTOM_IMAGE[IBSI_PHANTOM_MASK]
    result = extract_first_order(
        values,
        voxel_volume_mm3=IBSI_VOXEL_VOLUME_MM3,
        bin_width=1.0,
        bin_origin=1.0,
    )
    for feature, expected in IBSI_FIRST_ORDER_EXPECTED.items():
        assert result[feature] == pytest.approx(expected, rel=1e-4, abs=1e-4), feature


def test_glcm_3d_analytical_hand_calculated_block() -> None:
    # 2x2x2 block: top slice all 1s, bottom slice all 2s (FBS bin_width=1, origin=1).
    # 26-connectivity within 2x2x2 has C(8,2) = 28 unordered pairs (56 ordered symmetric pairs):
    # - 12 same-slice pairs (1,1) and 12 same-slice pairs (2,2) -> p(1,1) = p(2,2) = 12/56 = 3/14
    # - 16 cross-slice pairs -> p(1,2) = p(2,1) = 16/56 = 4/14
    block = np.array([[[1.0, 1.0], [1.0, 1.0]], [[2.0, 2.0], [2.0, 2.0]]], dtype=np.float64)
    mask = np.ones((2, 2, 2), dtype=bool)
    glcm = extract_glcm_3d(block, mask, bin_width=1.0, bin_origin=1.0)

    assert glcm["joint_maximum"] == pytest.approx(4.0 / 14.0, rel=1e-5)
    assert glcm["joint_average"] == pytest.approx(1.5, rel=1e-5)
    assert glcm["joint_variance"] == pytest.approx(0.25, rel=1e-5)
    assert glcm["contrast"] == pytest.approx(8.0 / 14.0, rel=1e-5)
    assert glcm["dissimilarity"] == pytest.approx(8.0 / 14.0, rel=1e-5)
    assert glcm["angular_second_moment"] == pytest.approx(50.0 / 196.0, rel=1e-5)
    assert glcm["autocorrelation"] == pytest.approx(31.0 / 14.0, rel=1e-5)


def test_glrlm_3d_analytical_hand_calculated_block() -> None:
    # 1x1x3 line of [1, 1, 2] embedded in a 3x3x3 volume:
    # Across 13 directions:
    # - 12 directions cut perpendicularly -> 3 runs of length 1 (two 1s, one 2) = 36 runs
    # - 1 direction runs along the line -> 1 run of (grey=1, len=2) + 1 run of (grey=2, len=1)
    # Total runs = 38: 24x(g=1,r=1), 1x(g=1,r=2), 13x(g=2,r=1).
    vol = np.zeros((3, 3, 3), dtype=np.float64)
    vol[1, 1, :] = [1.0, 1.0, 2.0]
    mask = np.zeros((3, 3, 3), dtype=bool)
    mask[1, 1, :] = True
    glrlm = extract_glrlm_3d(vol, mask, bin_width=1.0, bin_origin=1.0)

    assert glrlm["short_runs_emphasis"] == pytest.approx((37.0 + 0.25) / 38.0, rel=1e-5)
    assert glrlm["long_runs_emphasis"] == pytest.approx((37.0 + 4.0) / 38.0, rel=1e-5)
    assert glrlm["low_grey_level_run_emphasis"] == pytest.approx(
        (25.0 + 13.0 * 0.25) / 38.0, rel=1e-5
    )
    assert glrlm["high_grey_level_run_emphasis"] == pytest.approx(
        (25.0 + 13.0 * 4.0) / 38.0, rel=1e-5
    )
    assert glrlm["run_percentage"] == pytest.approx(38.0 / (3.0 * 13.0), rel=1e-5)


def test_texture_features_satisfy_ibsi_invariants_on_phantom() -> None:
    glcm = extract_glcm_3d(IBSI_PHANTOM_IMAGE, IBSI_PHANTOM_MASK, bin_width=1.0, bin_origin=1.0)
    glrlm = extract_glrlm_3d(IBSI_PHANTOM_IMAGE, IBSI_PHANTOM_MASK, bin_width=1.0, bin_origin=1.0)

    # Exact mathematical identities defined by IBSI for symmetric 3D GLCM and GLRLM:
    assert glcm["sum_average"] == pytest.approx(2.0 * glcm["joint_average"], rel=1e-5)
    assert glcm["dissimilarity"] == pytest.approx(glcm["difference_average"], rel=1e-5)
    assert 0.0 < glcm["angular_second_moment"] <= 1.0
    assert 0.0 < glcm["inverse_difference"] <= 1.0
    assert 0.0 < glrlm["short_runs_emphasis"] <= 1.0
    assert glrlm["long_runs_emphasis"] >= 1.0
    assert 0.0 < glrlm["run_percentage"] <= 1.0

    # Intensity shift invariance under Fixed Bin Size (FBS): shifting all voxels by +1000 HU
    # must leave every GLCM and GLRLM texture feature identical.
    shifted_glcm = extract_glcm_3d(
        IBSI_PHANTOM_IMAGE + 1000.0, IBSI_PHANTOM_MASK, bin_width=1.0, bin_origin=1001.0
    )
    shifted_glrlm = extract_glrlm_3d(
        IBSI_PHANTOM_IMAGE + 1000.0, IBSI_PHANTOM_MASK, bin_width=1.0, bin_origin=1001.0
    )
    assert shifted_glcm == glcm
    assert shifted_glrlm == glrlm
