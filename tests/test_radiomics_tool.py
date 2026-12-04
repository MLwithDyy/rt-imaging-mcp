"""Integration tests for the radiomics_extract_features MCP tool."""

from __future__ import annotations

import json
from pathlib import Path

import nibabel as nib
import numpy as np
import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.sequence import Sequence
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from rt_imaging_mcp.config import Config
from rt_imaging_mcp.security.errors import (
    FrameOfReferenceError,
    InvalidParameterError,
    NoStructureVoxelsError,
    NotImageSeriesError,
    StructureNotFoundError,
)
from rt_imaging_mcp.tools.radiomics import radiomics_extract_features


def _make_file_meta(sop_class_uid: str, sop_instance_uid: str) -> FileMetaDataset:
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = sop_class_uid
    meta.MediaStorageSOPInstanceUID = sop_instance_uid
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.ImplementationClassUID = generate_uid()
    return meta


def _write_ct_series(
    series_dir: Path,
    *,
    frame_uid: str,
    series_uid: str | None = None,
    shape_zyx: tuple[int, int, int] = (6, 16, 16),
    spacing_zyx: tuple[float, float, float] = (2.0, 1.0, 1.0),
    origin_xyz: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> None:
    series_dir.mkdir(parents=True, exist_ok=True)
    s_uid = series_uid or generate_uid()
    study_uid = generate_uid()
    ct_sop_class = "1.2.840.10008.5.1.4.1.1.2"
    rng = np.random.default_rng(42)

    nz, ny, nx = shape_zyx
    dz, dy, dx = spacing_zyx
    x0, y0, z0 = origin_xyz

    for z_idx in range(nz):
        sop_uid = generate_uid()
        ds = FileDataset(
            str(series_dir / f"ct_{z_idx:03d}.dcm"),
            {},
            file_meta=_make_file_meta(ct_sop_class, sop_uid),
            preamble=b"\x00" * 128,
        )
        ds.Modality = "CT"
        ds.PatientName = "SENSITIVE^PATIENT^NAME"
        ds.PatientID = "SECRET-ID-999"
        ds.StudyInstanceUID = study_uid
        ds.SeriesInstanceUID = s_uid
        ds.SOPClassUID = ct_sop_class
        ds.SOPInstanceUID = sop_uid
        ds.FrameOfReferenceUID = frame_uid
        ds.ImageOrientationPatient = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0]
        ds.ImagePositionPatient = [x0, y0, z0 + z_idx * dz]
        ds.PixelSpacing = [dy, dx]
        ds.SliceThickness = dz
        ds.Rows = ny
        ds.Columns = nx
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.BitsAllocated = 16
        ds.BitsStored = 16
        ds.HighBit = 15
        ds.PixelRepresentation = 1
        ds.RescaleSlope = 1.0
        ds.RescaleIntercept = -1000.0

        # Deterministic heterogeneous HU values inside central region.
        slice_arr = rng.integers(950, 1150, size=(ny, nx), dtype=np.int16)
        ds.PixelData = slice_arr.tobytes()
        pydicom.dcmwrite(str(series_dir / f"ct_{z_idx:03d}.dcm"), ds, enforce_file_format=True)


def _write_rtstruct(
    struct_path: Path,
    *,
    frame_uid: str,
    roi_number: int = 1,
    roi_name: str = "GTV",
    z_slices: list[float],
    box_xy: tuple[float, float, float, float] = (3.5, 11.5, 3.5, 11.5),
) -> None:
    rtstruct_sop_class = "1.2.840.10008.5.1.4.1.1.481.3"
    sop_uid = generate_uid()
    ds = FileDataset(
        str(struct_path),
        {},
        file_meta=_make_file_meta(rtstruct_sop_class, sop_uid),
        preamble=b"\x00" * 128,
    )
    ds.Modality = "RTSTRUCT"
    ds.PatientName = "SENSITIVE^PATIENT^NAME"
    ds.PatientID = "SECRET-ID-999"
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.SOPClassUID = rtstruct_sop_class
    ds.SOPInstanceUID = sop_uid

    ref_for = Dataset()
    ref_for.FrameOfReferenceUID = frame_uid
    ds.ReferencedFrameOfReferenceSequence = Sequence([ref_for])

    roi_def = Dataset()
    roi_def.ROINumber = roi_number
    roi_def.ROIName = roi_name
    roi_def.ROIGenerationAlgorithm = "MANUAL"
    ds.StructureSetROISequence = Sequence([roi_def])

    x_min, x_max, y_min, y_max = box_xy
    contours: list[Dataset] = []
    for z in z_slices:
        c_item = Dataset()
        c_item.ContourGeometricType = "CLOSED_PLANAR"
        c_item.NumberOfContourPoints = 4
        c_item.ContourData = [
            x_min,
            y_min,
            z,
            x_max,
            y_min,
            z,
            x_max,
            y_max,
            z,
            x_min,
            y_max,
            z,
        ]
        contours.append(c_item)

    roi_contour = Dataset()
    roi_contour.ReferencedROINumber = roi_number
    roi_contour.ContourSequence = Sequence(contours)
    ds.ROIContourSequence = Sequence([roi_contour])

    pydicom.dcmwrite(str(struct_path), ds, enforce_file_format=True)


def test_radiomics_dicom_series_end_to_end_and_privacy(tmp_path: Path) -> None:
    frame_uid = generate_uid()
    _write_ct_series(tmp_path / "ct_series", frame_uid=frame_uid)
    _write_rtstruct(
        tmp_path / "rtstruct.dcm",
        frame_uid=frame_uid,
        roi_number=1,
        roi_name="GTV",
        z_slices=[2.0, 4.0, 6.0, 8.0],
    )

    config = Config.from_root(tmp_path)
    result = radiomics_extract_features(
        config,
        image_path="ct_series",
        struct_path="rtstruct.dcm",
        roi_number=1,
        bin_width=25.0,
    )

    assert result["roi_number"] == 1
    assert result["name"] == "GTV"
    assert result["name_redacted"] is False
    assert result["image_source"] == "dicom_series"
    # 4 slices (z=2,4,6,8) x 8 rows (y=4..11) x 8 cols (x=4..11) = 256 voxels
    assert result["voxel_count"] == 256
    assert result["volume_cm3"] == pytest.approx(256 * 2.0 / 1000.0, rel=1e-3)
    assert set(result["features"].keys()) == {"first_order", "glcm", "glrlm"}
    assert len(result["features"]["first_order"]) == 18
    assert len(result["features"]["glcm"]) == 18
    assert len(result["features"]["glrlm"]) == 16

    # Rule R10/R11/R13: no PHI, UIDs, raw arrays, or absolute root paths in output.
    serialised = json.dumps(result)
    assert "SENSITIVE" not in serialised
    assert "SECRET-ID-999" not in serialised
    assert frame_uid not in serialised
    assert str(tmp_path) not in serialised


def test_radiomics_nifti_end_to_end_and_roi_redaction(tmp_path: Path) -> None:
    frame_uid = generate_uid()
    rng = np.random.default_rng(7)
    # LPS+ affine: 1.5 mm in x, 1.5 mm in y, 2.5 mm in z
    data_xyz = rng.normal(loc=40.0, scale=15.0, size=(12, 12, 5)).astype(np.float64)
    affine = np.diag([1.5, 1.5, 2.5, 1.0])
    nib.save(nib.Nifti1Image(data_xyz, affine), str(tmp_path / "ct.nii.gz"))

    _write_rtstruct(
        tmp_path / "rtstruct.dcm",
        frame_uid=frame_uid,
        roi_number=3,
        roi_name="Patient_John_Doe_Lesion",
        z_slices=[2.5, 5.0, 7.5],
        box_xy=(2.0, 10.0, 2.0, 10.0),
    )

    config = Config.from_root(tmp_path)
    result = radiomics_extract_features(
        config,
        image_path="ct.nii.gz",
        struct_path="rtstruct.dcm",
        roi_number=3,
        bin_count=16,
        feature_classes=["first_order", "glcm"],
    )

    assert result["image_source"] == "nifti"
    assert result["name"] is None
    assert result["name_redacted"] is True
    assert result["discretisation"] == {"method": "fixed_bin_number", "bin_count": 16}
    assert set(result["features"].keys()) == {"first_order", "glcm"}
    assert "glrlm" not in result["features"]


def test_radiomics_security_and_validation_guards(tmp_path: Path) -> None:
    frame_ct = generate_uid()
    frame_struct = generate_uid()
    _write_ct_series(tmp_path / "ct_series", frame_uid=frame_ct)
    _write_rtstruct(
        tmp_path / "rtstruct.dcm",
        frame_uid=frame_struct,
        roi_number=1,
        z_slices=[2.0, 4.0],
    )
    config = Config.from_root(tmp_path)

    # Rule R13: mismatched FrameOfReferenceUID must fail cleanly.
    with pytest.raises(FrameOfReferenceError):
        radiomics_extract_features(config, "ct_series", "rtstruct.dcm", roi_number=1)

    # Discretisation parameter validation (R13).
    with pytest.raises(InvalidParameterError):
        radiomics_extract_features(
            config, "ct_series", "rtstruct.dcm", roi_number=1, bin_width=10.0, bin_count=16
        )
    with pytest.raises(InvalidParameterError):
        radiomics_extract_features(
            config, "ct_series", "rtstruct.dcm", roi_number=1, bin_count=512
        )
    with pytest.raises(InvalidParameterError):
        radiomics_extract_features(
            config, "ct_series", "rtstruct.dcm", roi_number=1, feature_classes=["wavelet"]
        )

    # Non-existent ROI number.
    with pytest.raises(StructureNotFoundError):
        radiomics_extract_features(config, "ct_series", "rtstruct.dcm", roi_number=99)

    # Empty image directory -> NotImageSeriesError.
    (tmp_path / "empty_dir").mkdir()
    with pytest.raises(NotImageSeriesError):
        radiomics_extract_features(config, "empty_dir", "rtstruct.dcm", roi_number=1)

    _write_rtstruct(
        tmp_path / "outside.dcm",
        frame_uid=frame_ct,
        roi_number=1,
        z_slices=[100.0, 102.0],
    )
    with pytest.raises(NoStructureVoxelsError):
        radiomics_extract_features(config, "ct_series", "outside.dcm", roi_number=1)