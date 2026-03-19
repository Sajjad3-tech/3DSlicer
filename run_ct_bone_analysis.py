#!/usr/bin/env python3
"""Run a public chest CT analysis workflow inside 3D Slicer.

This script is intended to run inside the main 3D Slicer application using:

    Slicer --no-main-window --python-script run_ct_bone_analysis.py

or from the Slicer Python console:

    exec(open("run_ct_bone_analysis.py", encoding="utf-8").read())

Workflow:
1. Read local config and sample-data manifest
2. Download the public CTChest volume through Slicer SampleData
3. Segment high-density structures using Segment Editor
4. Compute Segment Statistics
5. Export volume, segmentation, labelmap, model, statistics, and screenshot

Note:
This is a demo-grade educational pipeline, not a clinically validated algorithm.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


# The imports below are available only inside the main Slicer application.
import SampleData  # type: ignore
import ScreenCapture  # type: ignore
import SegmentStatistics  # type: ignore
import slicer  # type: ignore
import vtk  # type: ignore


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = ROOT / "config" / "default_config.json"
DEFAULT_MANIFEST_PATH = ROOT / "data" / "sample_data_manifest.json"
DEFAULT_OUTPUT_DIR = ROOT / "outputs" / "default_run"


def log(message: str) -> None:
    print(f"[CTChestAnalysis] {message}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run public chest CT analysis in 3D Slicer.")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to JSON config file.")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST_PATH), help="Path to sample-data manifest JSON.")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR), help="Directory for generated outputs.")
    parser.add_argument("--sample-name", default=None, help="Override sample name from config/manifest.")
    args, _ = parser.parse_known_args(argv)
    return args


def read_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def clear_scene() -> None:
    slicer.mrmlScene.Clear(False)


def load_public_sample(manifest: dict):
    logic = SampleData.SampleDataLogic()
    result = logic.downloadFromURL(
        uris=manifest["uri"],
        fileNames=manifest["file_name"],
        nodeNames=manifest["node_name"],
        checksums=manifest["checksum"],
        loadFiles=True,
    )

    if isinstance(result, list):
        if not result:
            raise RuntimeError("SampleData download returned an empty result list.")
        volume_node = result[0]
    else:
        volume_node = result

    if volume_node is None:
        raise RuntimeError("Failed to load the CTChest sample volume.")

    return volume_node


def create_segment_editor(segmentation_node, source_volume_node):
    segment_editor_widget = slicer.qMRMLSegmentEditorWidget()
    segment_editor_widget.setMRMLScene(slicer.mrmlScene)

    segment_editor_node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentEditorNode", "SegmentEditor")
    segment_editor_widget.setMRMLSegmentEditorNode(segment_editor_node)
    segment_editor_widget.setSegmentationNode(segmentation_node)
    segment_editor_widget.setSourceVolumeNode(source_volume_node)

    return segment_editor_widget, segment_editor_node


def segment_high_density_structures(volume_node, config: dict):
    segmentation_node = slicer.mrmlScene.AddNewNodeByClass(
        "vtkMRMLSegmentationNode", "HighDensitySegmentation"
    )
    segmentation_node.CreateDefaultDisplayNodes()
    segmentation_node.SetReferenceImageGeometryParameterFromVolumeNode(volume_node)

    segment_name = config.get("segment_name", "HighDensityStructures")
    segment_id = segmentation_node.GetSegmentation().AddEmptySegment(segment_name)

    segment_editor_widget, segment_editor_node = create_segment_editor(segmentation_node, volume_node)
    segment_editor_node.SetSelectedSegmentID(segment_id)

    scalar_range = volume_node.GetImageData().GetScalarRange()
    threshold_min = float(config.get("threshold_min", 200))
    threshold_max = float(config.get("threshold_max", scalar_range[1]))

    log(f"Applying threshold: [{threshold_min}, {threshold_max}]")
    segment_editor_widget.setActiveEffectByName("Threshold")
    effect = segment_editor_widget.activeEffect()
    effect.setParameter("MinimumThreshold", str(threshold_min))
    effect.setParameter("MaximumThreshold", str(threshold_max))
    effect.self().onApply()

    minimum_island_size = int(config.get("minimum_island_size", 1000))
    log(f"Removing small islands below: {minimum_island_size} voxels")
    segment_editor_widget.setActiveEffectByName("Islands")
    effect = segment_editor_widget.activeEffect()
    effect.setParameter("Operation", "REMOVE_SMALL_ISLANDS")
    effect.setParameter("MinimumSize", str(minimum_island_size))
    effect.self().onApply()

    smoothing_method = config.get("smoothing_method", "GAUSSIAN")
    smoothing_parameter_mm = float(config.get("smoothing_parameter_mm", 1.0))
    log(f"Applying smoothing: method={smoothing_method}, parameter={smoothing_parameter_mm} mm")
    segment_editor_widget.setActiveEffectByName("Smoothing")
    effect = segment_editor_widget.activeEffect()
    effect.setParameter("SmoothingMethod", smoothing_method)
    if smoothing_method.upper() == "GAUSSIAN":
        effect.setParameter("GaussianStandardDeviationMm", str(smoothing_parameter_mm))
    else:
        effect.setParameter("KernelSizeMm", str(smoothing_parameter_mm))
    effect.self().onApply()

    segmentation_node.CreateClosedSurfaceRepresentation()
    display_node = segmentation_node.GetDisplayNode()
    if display_node:
        display_node.SetVisibility2DFill(True)
        display_node.SetVisibility2DOutline(True)
        display_node.SetVisibility3D(True)
        display_node.SetOpacity3D(0.7)

    # Cleanup editor objects.
    segment_editor_widget = None
    slicer.mrmlScene.RemoveNode(segment_editor_node)

    return segmentation_node


def compute_segment_statistics(segmentation_node, volume_node):
    stats_logic = SegmentStatistics.SegmentStatisticsLogic()
    parameter_node = stats_logic.getParameterNode()
    parameter_node.SetParameter("Segmentation", segmentation_node.GetID())
    parameter_node.SetParameter("ScalarVolume", volume_node.GetID())
    stats_logic.computeStatistics()
    return stats_logic


def export_statistics(stats_logic, output_csv_path: Path):
    table_node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLTableNode", "SegmentStatisticsTable")
    stats_logic.exportToTable(table_node)
    if not slicer.util.saveNode(table_node, str(output_csv_path)):
        raise RuntimeError(f"Failed to save statistics table to {output_csv_path}")
    return table_node


def export_segmentation_labelmap(segmentation_node, reference_volume_node, output_labelmap_path: Path):
    labelmap_node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLLabelMapVolumeNode", "HighDensityLabelmap")
    slicer.modules.segmentations.logic().ExportVisibleSegmentsToLabelmapNode(
        segmentation_node,
        labelmap_node,
        reference_volume_node,
    )
    if not slicer.util.saveNode(labelmap_node, str(output_labelmap_path)):
        raise RuntimeError(f"Failed to save labelmap to {output_labelmap_path}")
    return labelmap_node


def export_models(segmentation_node, models_dir: Path) -> list[Path]:
    models_dir.mkdir(parents=True, exist_ok=True)
    sh_node = slicer.mrmlScene.GetSubjectHierarchyNode()
    folder_item_id = sh_node.CreateFolderItem(sh_node.GetSceneItemID(), "ExportedModels")
    slicer.modules.segmentations.logic().ExportAllSegmentsToModels(segmentation_node, folder_item_id)

    item_ids = vtk.vtkIdList()
    sh_node.GetItemChildren(folder_item_id, item_ids)

    saved_paths: list[Path] = []
    for i in range(item_ids.GetNumberOfIds()):
        item_id = item_ids.GetId(i)
        model_node = sh_node.GetItemDataNode(item_id)
        if model_node is None:
            continue
        output_path = models_dir / f"{model_node.GetName()}.stl"
        if slicer.util.saveNode(model_node, str(output_path)):
            saved_paths.append(output_path)
    return saved_paths


def configure_views(volume_node, segmentation_node) -> None:
    slicer.util.setSliceViewerLayers(background=volume_node)
    layout_manager = slicer.app.layoutManager()
    if layout_manager:
        layout_manager.setLayout(slicer.vtkMRMLLayoutNode.SlicerLayoutFourUpView)
    try:
        slicer.util.resetSliceViews()
    except Exception:
        pass

    segmentation_node.CreateClosedSurfaceRepresentation()
    display_node = segmentation_node.GetDisplayNode()
    if display_node:
        display_node.SetVisibility3D(True)
        display_node.SetOpacity3D(0.7)


def capture_overview(output_png_path: Path) -> None:
    cap = ScreenCapture.ScreenCaptureLogic()
    cap.showViewControllers(False)
    cap.captureImageFromView(None, str(output_png_path))
    cap.showViewControllers(True)


def write_metadata(path: Path, metadata: dict) -> None:
    with path.open("w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)

    config_path = Path(args.config).resolve()
    manifest_path = Path(args.manifest).resolve()
    output_dir = Path(args.output_dir).resolve()
    models_dir = output_dir / "models"

    ensure_dir(output_dir)
    ensure_dir(models_dir)

    config = read_json(config_path)
    manifest = read_json(manifest_path)

    if args.sample_name:
        config["sample_name"] = args.sample_name
        manifest["sample_name"] = args.sample_name

    log("Clearing scene")
    clear_scene()

    log("Downloading/loading public sample")
    volume_node = load_public_sample(manifest)
    volume_node.SetName(manifest.get("node_name", "CTChest"))

    source_volume_path = output_dir / "ct_chest_source.nrrd"
    log("Saving source CT volume")
    if not slicer.util.saveNode(volume_node, str(source_volume_path)):
        raise RuntimeError(f"Failed to save source volume to {source_volume_path}")

    log("Running segmentation")
    segmentation_node = segment_high_density_structures(volume_node, config)

    segmentation_path = output_dir / "high_density_segmentation.seg.nrrd"
    if config.get("save_segmentation", True):
        log("Saving segmentation node")
        if not slicer.util.saveNode(segmentation_node, str(segmentation_path)):
            raise RuntimeError(f"Failed to save segmentation to {segmentation_path}")

    labelmap_path = output_dir / "high_density_labelmap.nrrd"
    if config.get("save_labelmap", True):
        log("Exporting labelmap")
        export_segmentation_labelmap(segmentation_node, volume_node, labelmap_path)

    stl_paths: list[Path] = []
    if config.get("save_stl", True):
        log("Exporting STL model(s)")
        stl_paths = export_models(segmentation_node, models_dir)

    log("Computing statistics")
    stats_logic = compute_segment_statistics(segmentation_node, volume_node)
    stats_csv_path = output_dir / "segment_statistics.csv"
    export_statistics(stats_logic, stats_csv_path)

    screenshot_path = output_dir / "overview.png"
    if config.get("capture_screenshot", True):
        log("Capturing screenshot")
        configure_views(volume_node, segmentation_node)
        capture_overview(screenshot_path)

    metadata = {
        "sample_name": manifest.get("sample_name", "CTChest"),
        "source_volume": str(source_volume_path),
        "segmentation": str(segmentation_path),
        "labelmap": str(labelmap_path),
        "statistics_csv": str(stats_csv_path),
        "screenshot": str(screenshot_path),
        "models": [str(path) for path in stl_paths],
        "threshold_min": config.get("threshold_min", 200),
        "threshold_max": config.get("threshold_max", 3000),
        "minimum_island_size": config.get("minimum_island_size", 1000),
        "smoothing_method": config.get("smoothing_method", "GAUSSIAN"),
        "smoothing_parameter_mm": config.get("smoothing_parameter_mm", 1.0),
        "note": "Educational threshold-based 3D Slicer workflow; not clinically validated.",
    }

    if config.get("save_scene_summary_json", True):
        write_metadata(output_dir / "run_metadata.json", metadata)

    log("Completed successfully")
    for key, value in metadata.items():
        log(f"{key}: {value}")


if __name__ == "__main__":
    main(sys.argv[1:])
