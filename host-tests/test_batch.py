"""Testes host para execução parcial e agregação de exportação em lote."""

from pathlib import Path

from catalog_anchor.application.batch_service import BatchItem, execute_batch_export
from catalog_anchor.core.results import ExportArtifact, ExportStatus
from catalog_anchor.core.rules import ObjectFact, SceneFacts


def _scene(name):
    return SceneFacts(objects=(ObjectFact(name=name, object_type="MESH", has_uv_map=True, uv_count=1),))


def _exporter(path, *, selected_only=False, export_format="GLB"):
    target = Path(path)
    target.write_bytes(b"fake-verified-glb" * 12)
    return ExportArtifact(path=str(target), format="glb", size_bytes=target.stat().st_size, sha256="b" * 64, exporter="batch-test")


def test_batch_reports_partial_failure_without_claiming_full_success(tmp_path):
    items = [BatchItem("Good", _scene("SM_Good")), BatchItem("Bad", _scene("Invalid"))]
    result = execute_batch_export(items, target="godot", output_dir=tmp_path, exporter=_exporter)
    assert result.status is ExportStatus.PARTIAL
    assert not result.success
    assert len(result.succeeded) == 1
    assert len(result.failed) == 1


def test_batch_sanitizes_colliding_collection_names(tmp_path):
    items = [BatchItem("Pack A", _scene("SM_PackA")), BatchItem("Pack_A", _scene("SM_PackB"))]
    result = execute_batch_export(items, target="godot", output_dir=tmp_path, exporter=_exporter)
    assert result.success
    output_names = {Path(path).name for item in result.results for path in item.output_files}
    assert len(output_names) == 2
    assert "Pack_A.glb" not in output_names or any(name.startswith("Pack_A__") for name in output_names)


def test_batch_forwards_explicit_export_format(tmp_path):
    received = []

    def exporter(path, *, selected_only=True, export_format=None):
        received.append(export_format)
        target = Path(path)
        target.write_bytes(b"batch-explicit-format" * 8)
        return ExportArtifact(
            path=str(target), format="glb", size_bytes=target.stat().st_size,
            sha256="d" * 64, exporter="batch-format-test",
        )

    result = execute_batch_export(
        [BatchItem("Pack", _scene("SM_Pack"))], target="unity",
        output_dir=tmp_path, export_format="GLB", exporter=exporter,
    )
    assert result.success
    assert received == ["GLB"]
