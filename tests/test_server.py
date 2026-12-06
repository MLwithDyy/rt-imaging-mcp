"""End-to-end through the MCP server object: what a client actually sees (R1, R2, R4, R6, R7)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from rt_imaging_mcp.config import Config
from rt_imaging_mcp.server import build_parser, config_from_args, create_server
from tests.synthetic import (
    ALL_RT_IDENTIFYING_VALUES,
    FAKE_ROI_NAME,
    BeamSpec,
    RoiSpec,
    extrude,
    square,
    write_dicom,
    write_nifti,
    write_rtdose,
    write_rtplan,
    write_rtstruct,
)

EXPECTED_TOOLS = {
    "dicom_scan_directory",
    "dicom_get_metadata",
    "dicom_list_allowed_tags",
    "nifti_info",
    "rt_structure_summary",
    "rt_dose_summary",
    "rt_plan_summary",
    "rt_dvh_metrics",
    "radiomics_extract_features",
}


DVH_ARGUMENTS: dict[str, Any] = {
    "struct_path": "dvh_struct.dcm",
    "dose_path": "dvh_dose.dcm",
    "roi_number": 1,
}


def call(server: MCPServer, name: str, arguments: dict[str, Any]) -> Any:
    return asyncio.run(server.call_tool(name, arguments))


def result_text(result: Any) -> str:
    return "".join(getattr(block, "text", "") for block in result.content) + json.dumps(
        result.structured_content, default=str
    )


def _visible_chain(error: BaseException) -> list[BaseException]:
    """Exceptions a printed traceback would show: causes, and contexts unless suppressed."""
    chain: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in chain:
        chain.append(current)
        if current.__cause__ is not None:
            current = current.__cause__
        elif not current.__suppress_context__:
            current = current.__context__
        else:
            current = None
    return chain


@pytest.fixture
def server(root: Path) -> MCPServer:
    (root / "PatientFolderBudi").mkdir()
    write_dicom(root / "PatientFolderBudi" / "IM0001")
    write_nifti(root / "vol")
    rois = [
        RoiSpec(1, "PTV", "PTV", "MANUAL", extrude(square(0, 0, 10), [0.0, 1.0, 2.0])),
        RoiSpec(2, FAKE_ROI_NAME, "ORGAN", "MANUAL", extrude(square(0, 0, 4), [0.0, 1.0])),
    ]
    write_rtstruct(root / "struct.dcm", rois)
    write_rtdose(root / "dose.dcm", np.full((3, 4, 4), 1000, dtype=np.uint32))
    write_rtplan(root / "plan.dcm", [BeamSpec(1), BeamSpec(2, gantry=90.0)])
    dvh_rois = [RoiSpec(1, "PTV", "PTV", "MANUAL", extrude(square(-1, -1, 10), [0, 2, 4, 6, 8]))]
    write_rtstruct(root / "dvh_struct.dcm", dvh_rois)
    write_rtdose(
        root / "dvh_dose.dcm",
        np.full((6, 10, 10), 10_000, dtype=np.uint32),
        scaling=0.001,
        pixel_spacing=(2.0, 2.0),
        slice_offsets=[0, 2, 4, 6, 8, 10],
        origin=(0.0, 0.0, 0.0),
    )
    return create_server(Config.from_root(root))


def test_exactly_the_expected_tools_are_exposed(server: MCPServer) -> None:
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert names == EXPECTED_TOOLS


def test_all_tools_declare_read_only(server: MCPServer) -> None:
    for tool in asyncio.run(server.list_tools()):
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.open_world_hint is False


def test_no_tool_output_contains_identifiers_or_pixels(server: MCPServer, root: Path) -> None:
    outputs = [
        call(server, "dicom_scan_directory", {}),
        call(server, "dicom_scan_directory", {"opaque_paths": True}),
        call(server, "dicom_get_metadata", {"path": "PatientFolderBudi/IM0001"}),
        call(server, "dicom_list_allowed_tags", {}),
        call(server, "nifti_info", {"path": "vol.nii"}),
        call(server, "rt_structure_summary", {"path": "struct.dcm"}),
        call(server, "rt_dose_summary", {"path": "dose.dcm"}),
        call(server, "rt_plan_summary", {"path": "plan.dcm"}),
        call(server, "rt_dvh_metrics", DVH_ARGUMENTS),
    ]
    for output in outputs:
        text = result_text(output)
        for value in ALL_RT_IDENTIFYING_VALUES:
            assert value not in text
        assert str(root) not in text
        assert len(text) < 10_000


def test_error_results_are_static_and_do_not_leak(server: MCPServer, root: Path) -> None:
    cases = [
        ("dicom_scan_directory", {"directory": "../x"}),
        ("dicom_scan_directory", {"directory": "SecretPatientName"}),
        ("dicom_get_metadata", {"path": "PatientFolderBudi/IM0001", "keywords": ["PatientName"]}),
        ("dicom_get_metadata", {"path": "vol.nii"}),
        ("nifti_info", {"path": "PatientFolderBudi/IM0001"}),
        ("rt_structure_summary", {"path": "PatientFolderBudi/IM0001"}),
        ("rt_structure_summary", {"path": "../struct.dcm"}),
        ("rt_dose_summary", {"path": "PatientFolderBudi/IM0001"}),
        ("rt_dose_summary", {"path": "struct.dcm"}),
        ("rt_plan_summary", {"path": "dose.dcm"}),
        ("rt_plan_summary", {"path": "../plan.dcm"}),
        ("rt_dvh_metrics", {**DVH_ARGUMENTS, "roi_number": 99}),
        ("rt_dvh_metrics", {**DVH_ARGUMENTS, "struct_path": "../struct.dcm"}),
        ("rt_dvh_metrics", {**DVH_ARGUMENTS, "dose_path": "dose.dcm"}),  # grid far from structure
        ("rt_dvh_metrics", {**DVH_ARGUMENTS, "dose_percentages": [150]}),
    ]
    for name, arguments in cases:
        with pytest.raises(ToolError) as info:
            call(server, name, arguments)
        message = str(info.value)
        assert str(root) not in message
        assert "SecretPatientName" not in message
        for value in ALL_RT_IDENTIFYING_VALUES:
            assert value not in message


def test_unexpected_exceptions_are_replaced_by_a_static_message(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rt_imaging_mcp.tools import dicom

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("SECRET-PATIENT-NAME-IN-LIBRARY-ERROR")

    monkeypatch.setattr(dicom, "dicom_list_allowed_tags", boom)
    server = create_server(Config.from_root(root))
    with pytest.raises(ToolError) as info:
        call(server, "dicom_list_allowed_tags", {})
    assert "SECRET" not in str(info.value)
    assert "internal error" in str(info.value)
    # Everything a traceback would display must be free of the original exception.
    for error in _visible_chain(info.value):
        assert "SECRET" not in str(error)
        assert not isinstance(error, RuntimeError)


def test_server_works_through_scan_then_metadata(server: MCPServer) -> None:
    scan = call(server, "dicom_scan_directory", {}).structured_content
    ct_series = next(item for item in scan["series"] if item["modality"] == "CT")
    first_file = ct_series["first_file"]
    meta = call(server, "dicom_get_metadata", {"path": first_file}).structured_content
    assert meta["metadata"]["Modality"] == "CT"


def test_parser_has_no_default_root(monkeypatch: pytest.MonkeyPatch) -> None:
    from rt_imaging_mcp.config import ENV_ROOT
    from rt_imaging_mcp.security.errors import ConfigError

    monkeypatch.delenv(ENV_ROOT, raising=False)
    with pytest.raises(ConfigError):
        config_from_args(build_parser().parse_args([]))


def test_parser_rejects_unknown_or_blocked_opt_in_tags(root: Path) -> None:
    from rt_imaging_mcp.security.errors import ConfigError

    for tag in ("PatientName", "NotARealTag"):
        args = build_parser().parse_args(["--root", str(root), "--enable-tag", tag])
        with pytest.raises(ConfigError):
            config_from_args(args)


def test_dose_and_plan_through_server(server: MCPServer) -> None:
    dose = call(server, "rt_dose_summary", {"path": "dose.dcm"}).structured_content
    assert dose["max_dose"] == pytest.approx(1.0)
    plan = call(server, "rt_plan_summary", {"path": "plan.dcm"}).structured_content
    assert plan["beam_count"] == 2
    assert [beam["gantry_angle_start"] for beam in plan["beams"]] == [0.0, 90.0]


def test_dvh_through_server(server: MCPServer) -> None:
    result = call(server, "rt_dvh_metrics", DVH_ARGUMENTS).structured_content
    assert result["voxel_count"] == 125
    assert result["d_metrics_gy"] == {"D95": 10.0, "D50": 10.0, "D2": 10.0}
    assert result["v_metrics"]["V20Gy"]["percent"] == 0.0
    assert result["name"] == "PTV"
    assert result["inside_grid"] is True


def test_parser_accepts_roi_names(root: Path) -> None:
    args = build_parser().parse_args(["--root", str(root), "--enable-roi-name", "Rectum_Spare"])
    assert config_from_args(args).extra_roi_names == frozenset({"Rectum_Spare"})


def test_rt_summary_through_server_shows_redaction(server: MCPServer) -> None:
    summary = call(server, "rt_structure_summary", {"path": "struct.dcm"}).structured_content
    by_number = {roi["roi_number"]: roi for roi in summary["rois"]}
    assert by_number[1]["name"] == "PTV"
    assert by_number[2]["name"] is None
    assert by_number[2]["name_redacted"] is True


def test_parser_accepts_valid_opt_in_tag(root: Path) -> None:
    args = build_parser().parse_args(["--root", str(root), "--enable-tag", "StudyDescription"])
    config = config_from_args(args)
    assert config.enabled_opt_in_tags == frozenset({"StudyDescription"})
    assert config.root == root


def test_main_exits_without_root(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from rt_imaging_mcp.config import ENV_ROOT
    from rt_imaging_mcp.server import main

    monkeypatch.delenv(ENV_ROOT, raising=False)
    with pytest.raises(SystemExit) as info:
        main([])
    assert info.value.code == 2
    assert "Provide --root" in capsys.readouterr().err


def test_radiomics_through_server(root: Path) -> None:
    from tests.test_radiomics_tool import _write_ct_series, _write_rtstruct

    frame_uid = "1.2.826.0.1.3680043.8.498.99999999"
    _write_ct_series(root / "rad_ct", frame_uid=frame_uid)
    _write_rtstruct(
        root / "rad_struct.dcm",
        frame_uid=frame_uid,
        roi_number=1,
        roi_name="GTV",
        z_slices=[2.0, 4.0, 6.0, 8.0],
    )
    srv = create_server(Config.from_root(root))
    result = call(
        srv,
        "radiomics_extract_features",
        {
            "image_path": "rad_ct",
            "struct_path": "rad_struct.dcm",
            "roi_number": 1,
            "bin_width": 25.0,
        },
    ).structured_content
    assert result["voxel_count"] == 256
    assert result["name"] == "GTV"
    assert set(result["features"].keys()) == {"first_order", "glcm", "glrlm"}
