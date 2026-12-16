"""Guarda contra anotações adiadas em classes com bpy.props."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_rna_property_modules_do_not_postpone_annotations():
    paths = [
        ROOT / "catalog_anchor/operators/export_op.py",
        ROOT / "catalog_anchor/operators/validate_op.py",
        ROOT / "catalog_anchor/ui/panel.py",
    ]
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports_future_annotations = any(
            isinstance(node, ast.ImportFrom)
            and node.module == "__future__"
            and any(alias.name == "annotations" for alias in node.names)
            for node in tree.body
        )
        has_rna_properties = "bpy.props." in path.read_text(encoding="utf-8")
        assert not (imports_future_annotations and has_rna_properties), path


def test_all_blender_operator_property_annotations_are_annotated_assignments():
    path = ROOT / "catalog_anchor/operators/export_op.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    declarations = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.annotation, ast.Call)
        and isinstance(node.annotation.func, ast.Attribute)
        and isinstance(node.annotation.func.value, ast.Attribute)
        and node.annotation.func.value.attr == "props"
    ]
    assert len(declarations) >= 10
