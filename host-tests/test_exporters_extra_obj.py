"""Testes do exportador/validador OBJ/MTL (operador ``wm.obj_export`` simulado por contrato)."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from catalog_anchor.exporters import obj as obj_module
from catalog_anchor.exporters.obj import (
    ExportError,
    ExportOptionError,
    ObjValidationError,
    default_obj_operator_options,
    export_obj,
    operator_property_names,
    validate_mtl_file,
    validate_obj_file,
)

CUBE_VERTICES = [(-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1), (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)]
CUBE_FACES = [(1, 2, 3, 4), (5, 8, 7, 6), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 8, 4), (5, 1, 4, 8)]


def cube_obj(*, mtllib: str | None = "cube.mtl", material: str | None = "Mat", style: str = "full") -> str:
    lines = ["# Blender 4.2.0", "# www.blender.org"]
    if mtllib:
        lines.append(f"mtllib {mtllib}")
    lines.append("o Cube")
    lines.extend(f"v {x}.000000 {y}.000000 {z}.000000" for x, y, z in CUBE_VERTICES)
    lines.extend(["vt 0.0 0.0", "vt 1.0 0.0", "vt 1.0 1.0", "vt 0.0 1.0", "vn 0.0 0.0 1.0"])
    if material:
        lines.append(f"usemtl {material}")
    lines.append("s 0")
    for face in CUBE_FACES:
        if style == "full":
            lines.append("f " + " ".join(f"{i}/{(n % 4) + 1}/1" for n, i in enumerate(face)))
        elif style == "normals":
            lines.append("f " + " ".join(f"{i}//1" for i in face))
        else:
            lines.append("f " + " ".join(str(i) for i in face))
    return "\n".join(lines) + "\n"


MTL_BASIC = "newmtl Mat\nNs 250.0\nKa 1.0 1.0 1.0\nKd 0.8 0.8 0.8\nKs 0.5 0.5 0.5\nKe 0 0 0\nNi 1.45\nd 1.0\nillum 2\n"


def write_cube(folder: Path, name: str = "cube", *, mtl: str | None = MTL_BASIC, **kwargs) -> Path:
    path = folder / f"{name}.obj"
    path.write_text(cube_obj(**kwargs), encoding="utf-8")
    if mtl is not None:
        (folder / "cube.mtl").write_text(mtl, encoding="utf-8")
    return path


def expect_code(callable_, code: str) -> ObjValidationError:
    with pytest.raises(ObjValidationError) as caught:
        callable_()
    assert caught.value.code == code, str(caught.value)
    return caught.value


# ---------------------------------------------------------------------------
# validate_obj_file: caminho feliz
# ---------------------------------------------------------------------------


def test_validate_full_cube_reports_counts_and_auxiliary_files(tmp_path):
    (tmp_path / "wood.png").write_bytes(b"png")
    path = write_cube(tmp_path, mtl=MTL_BASIC + "map_Kd wood.png\n")
    report = validate_obj_file(path)
    assert (report.vertex_count, report.texcoord_count, report.normal_count) == (8, 4, 1)
    assert (report.face_count, report.triangle_count) == (6, 12)
    assert report.object_names == ("Cube",)
    assert report.materials_used == ("Mat",)
    assert report.materials_defined == ("Mat",)
    assert report.textures == (str((tmp_path / "wood.png").resolve()),)
    assert report.auxiliary_files == tuple(sorted([str((tmp_path / "cube.mtl").resolve()), str((tmp_path / "wood.png").resolve())]))
    assert report.warnings == ()
    payload = json.loads(json.dumps(report.to_dict()))
    assert payload["triangle_count"] == 12 and payload["materials_used"] == ["Mat"]


@pytest.mark.parametrize("style", ["full", "normals", "plain"])
def test_validate_accepts_all_face_index_styles(tmp_path, style):
    path = write_cube(tmp_path, style=style)
    assert validate_obj_file(path).face_count == 6


def test_validate_supports_negative_relative_indices_and_primitives(tmp_path):
    path = tmp_path / "rel.obj"
    path.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf -3 -2 -1\nl -3 -1\np -2\nvt 0 0\nf -3/-1 -2/-1 -1/-1\n", encoding="utf-8")
    report = validate_obj_file(path)
    assert (report.face_count, report.polyline_count, report.point_count) == (2, 1, 1)


def test_validate_accepts_forward_references_declared_later(tmp_path):
    path = tmp_path / "forward.obj"
    path.write_text("f 1 2 3\nv 0 0 0\nv 1 0 0\nv 0 1 0\n", encoding="utf-8")
    assert validate_obj_file(path).triangle_count == 1


def test_validate_handles_line_continuation_bom_crlf_and_inline_comments(tmp_path):
    path = tmp_path / "odd.obj"
    path.write_bytes(
        b"\xef\xbb\xbfv 0 0 0 # origem\r\nv 1 0 0\r\nv 0 1 0\r\nf 1 \\\r\n 2 \\\r\n 3 # triangulo\r\n"
    )
    report = validate_obj_file(path)
    assert (report.vertex_count, report.face_count) == (3, 1)


def test_validate_vertex_color_and_w_components(tmp_path):
    path = tmp_path / "color.obj"
    path.write_text("v 0 0 0 1 0 0\nv 1 0 0 0.5\nv 0 1 0 1 1 1 1\nf 1 2 3\n", encoding="utf-8")
    assert validate_obj_file(path).vertex_count == 3


def test_validate_curves_and_surfaces_check_indices(tmp_path):
    path = tmp_path / "curve.obj"
    path.write_text("v 0 0 0\nv 1 0 0\nv 1 1 0\nv 0 1 0\ncstype bspline\ndeg 2\ncurv 0.0 1.0 1 2 3 4\nparm u 0 1\nend\n", encoding="utf-8")
    report = validate_obj_file(path)
    assert report.curve_count == 1 and report.face_count == 0


def test_validate_mtllib_with_spaces_in_name(tmp_path):
    (tmp_path / "my materials.mtl").write_text(MTL_BASIC, encoding="utf-8")
    path = write_cube(tmp_path, mtllib="my materials.mtl", mtl=None)
    assert validate_obj_file(path).materials_defined == ("Mat",)


def test_validate_multiple_mtllibs_in_one_statement(tmp_path):
    (tmp_path / "a.mtl").write_text("newmtl A\nKd 1 1 1\n", encoding="utf-8")
    (tmp_path / "b.mtl").write_text("newmtl B\nKd 0 0 0\n", encoding="utf-8")
    path = tmp_path / "multi.obj"
    path.write_text("mtllib a.mtl b.mtl\nv 0 0 0\nv 1 0 0\nv 0 1 0\nusemtl B\nf 1 2 3\n", encoding="utf-8")
    assert validate_obj_file(path).materials_defined == ("A", "B")


def test_validate_empty_usemtl_from_blender_is_accepted(tmp_path):
    path = write_cube(tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace("usemtl Mat", "usemtl "), encoding="utf-8")
    assert validate_obj_file(path).materials_used == ()


# ---------------------------------------------------------------------------
# validate_obj_file: erros (um por código)
# ---------------------------------------------------------------------------


def _write(tmp_path, content: str, name: str = "x.obj") -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


TRI = "v 0 0 0\nv 1 0 0\nv 0 1 0\n"


@pytest.mark.parametrize(
    "body, code",
    [
        ("v 1 2\nf 1 1 1\n", "OBJ_VERTEX_INVALID"),
        ("v 1 2 nan\n", "OBJ_VERTEX_INVALID"),
        ("v 1 2 abc\n", "OBJ_VERTEX_INVALID"),
        (TRI + "vt 1 2 3 4\nf 1 2 3\n", "OBJ_TEXCOORD_INVALID"),
        (TRI + "vn 1 2\nf 1 2 3\n", "OBJ_NORMAL_INVALID"),
        (TRI + "vp\nf 1 2 3\n", "OBJ_PARAMETER_INVALID"),
        (TRI + "f 1 2\n", "OBJ_FACE_INVALID"),
        (TRI + "vt 0 0\nf 1/1 2 3\n", "OBJ_FACE_INVALID"),
        (TRI + "f 1/ 2/ 3/\n", "OBJ_FACE_INVALID"),
        (TRI + "f a b c\n", "OBJ_FACE_INVALID"),
        (TRI + "f 1 2 9\n", "OBJ_INDEX_OUT_OF_RANGE"),
        (TRI + "f 0 1 2\n", "OBJ_INDEX_OUT_OF_RANGE"),
        (TRI + "f -9 1 2\n", "OBJ_INDEX_OUT_OF_RANGE"),
        (TRI + "vt 0 0\nf 1/5 2/1 3/1\n", "OBJ_INDEX_OUT_OF_RANGE"),
        (TRI + "vn 0 0 1\nf 1//2 2//1 3//1\n", "OBJ_INDEX_OUT_OF_RANGE"),
        (TRI + "l 1\n", "OBJ_LINE_INVALID"),
        (TRI + "l 1/1 2\n", "OBJ_FACE_INVALID"),
        (TRI + "p\n", "OBJ_POINT_INVALID"),
        (TRI + "p 1/1\n", "OBJ_POINT_INVALID"),
        (TRI + "curv 0 1\n", "OBJ_CURVE_INVALID"),
        (TRI + "surf 0 1 0 1\n", "OBJ_CURVE_INVALID"),
        (TRI + "mtllib\nf 1 2 3\n", "OBJ_MTLLIB_INVALID"),
        (TRI + "mtllib ausente.mtl\nf 1 2 3\n", "OBJ_REFERENCE_MISSING"),
        (TRI + "mtllib /etc/materiais.mtl\nf 1 2 3\n", "OBJ_PATH_NOT_PORTABLE"),
        (TRI + "mtllib C:/materiais.mtl\nf 1 2 3\n", "OBJ_PATH_NOT_PORTABLE"),
        (TRI + "mtllib https://exemplo.com/a.mtl\nf 1 2 3\n", "OBJ_PATH_NOT_PORTABLE"),
        (TRI + "mtllib ../fora.mtl\nf 1 2 3\n", "OBJ_PATH_NOT_CONFINED"),
        ("# somente comentario\nv 0 0 0\n", "OBJ_NO_GEOMETRY"),
        ("f 1 2 3\n", "OBJ_INDEX_OUT_OF_RANGE"),
        ("o vazio\n", "OBJ_NO_GEOMETRY"),
    ],
)
def test_validate_obj_error_codes(tmp_path, body, code):
    (tmp_path.parent / "fora.mtl").write_text(MTL_BASIC, encoding="utf-8")
    expect_code(lambda: validate_obj_file(_write(tmp_path, body)), code)


def test_validate_obj_missing_and_empty_files(tmp_path):
    expect_code(lambda: validate_obj_file(tmp_path / "nao_existe.obj"), "OBJ_FILE_MISSING")
    (tmp_path / "vazio.obj").write_bytes(b"")
    expect_code(lambda: validate_obj_file(tmp_path / "vazio.obj"), "OBJ_FILE_EMPTY")


def test_validate_obj_rejects_invalid_utf8_with_line_number(tmp_path):
    path = tmp_path / "latin1.obj"
    path.write_bytes(b"v 0 0 0\no caf\xe9\n")
    error = expect_code(lambda: validate_obj_file(path), "OBJ_ENCODING_INVALID")
    assert error.line == 2 and "latin1.obj:2" in str(error)


def test_validate_obj_rejects_overlong_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(obj_module, "MAX_LINE_BYTES", 64)
    path = _write(tmp_path, "v " + "1 " * 100 + "\n")
    expect_code(lambda: validate_obj_file(path), "OBJ_LINE_TOO_LONG")


def test_validate_obj_undefined_material(tmp_path):
    path = write_cube(tmp_path, material="Inexistente")
    error = expect_code(lambda: validate_obj_file(path), "OBJ_MATERIAL_UNDEFINED")
    assert "Inexistente" in str(error)


def test_error_index_reports_line_of_first_offender(tmp_path):
    path = _write(tmp_path, TRI + "f 1 2 3\nf 1 2 7\n")
    assert expect_code(lambda: validate_obj_file(path), "OBJ_INDEX_OUT_OF_RANGE").line == 5


# ---------------------------------------------------------------------------
# validate_obj_file: avisos
# ---------------------------------------------------------------------------


def test_warnings_for_degenerate_unknown_and_material_without_library(tmp_path):
    path = _write(tmp_path, TRI + "foo bar\nfoo baz\no \ns abc\nusemtl M\nf 1 1 2\ng grupo\nf 1 2 3\n")
    report = validate_obj_file(path)
    codes = [item.code for item in report.warnings]
    assert codes.count("OBJ_UNKNOWN_STATEMENT") == 1
    for expected in ("OBJ_DEGENERATE_FACE", "OBJ_OBJECT_NAME_MISSING", "OBJ_SMOOTH_GROUP_INVALID", "OBJ_MATERIAL_WITHOUT_LIBRARY"):
        assert expected in codes
    assert all(item.level.value == "warning" for item in report.warnings)


def test_mtl_warnings_propagate_to_obj_report(tmp_path):
    path = write_cube(tmp_path, mtl=MTL_BASIC + "newmtl Mat\nKd 1 1 1\nfoo 1\n")
    codes = {item.code for item in validate_obj_file(path).warnings}
    assert {"MTL_DUPLICATE_MATERIAL", "MTL_UNKNOWN_STATEMENT"} <= codes


# ---------------------------------------------------------------------------
# MTL
# ---------------------------------------------------------------------------


def _mtl(tmp_path, content: str) -> Path:
    path = tmp_path / "m.mtl"
    path.write_text(content, encoding="utf-8")
    return path


def test_mtl_texture_options_are_skipped_and_paths_with_spaces_preserved(tmp_path):
    for name in ("a.png", "b.png", "c d.png", "e.png"):
        (tmp_path / name).write_bytes(b"x")
    report = validate_mtl_file(
        _mtl(
            tmp_path,
            "newmtl M\n"
            "map_Kd -o 0 0 0 -s 1 1 1 -t 0 0 0 a.png\n"
            "map_Bump -bm 1.000000 b.png\n"
            "map_Ks -blendu on -clamp on c d.png\n"
            "map_Ke \"e.png\"\n",
        )
    )
    assert [Path(item).name for item in report.textures] == ["a.png", "b.png", "c d.png", "e.png"]
    assert report.materials == ("M",)


def test_mtl_pbr_and_spectral_directives_accepted(tmp_path):
    report = validate_mtl_file(_mtl(tmp_path, "newmtl M\nKd spectral file.rfl 1\nKe xyz 0.1 0.2 0.3\nPr 0.5\nPm 1\nPs 0\nPc 1\nPcr 0.03\naniso 0.1\nanisor 0.2\nd -halo 0.5\nTf 1 1 1\nTr 0\n"))
    assert report.warnings == ()


@pytest.mark.parametrize(
    "content, code",
    [
        ("newmtl\n", "MTL_MATERIAL_NAME_MISSING"),
        ("Kd 1 1 1\n", "MTL_STATEMENT_OUTSIDE_MATERIAL"),
        ("newmtl M\nKd 1 2\n", "MTL_VALUE_INVALID"),
        ("newmtl M\nKd 1 2 x\n", "MTL_VALUE_INVALID"),
        ("newmtl M\nKe spectral\n", "MTL_VALUE_INVALID"),
        ("newmtl M\nNs abc\n", "MTL_VALUE_INVALID"),
        ("newmtl M\nd 1 2\n", "MTL_VALUE_INVALID"),
        ("newmtl M\nillum 11\n", "MTL_VALUE_INVALID"),
        ("newmtl M\nillum x\n", "MTL_VALUE_INVALID"),
        ("newmtl M\nmap_Kd\n", "MTL_TEXTURE_PATH_MISSING"),
        ("newmtl M\nmap_Kd -bm\n", "MTL_TEXTURE_OPTION_INVALID"),
        ("newmtl M\nmap_Kd -o tex.png\n", "MTL_TEXTURE_OPTION_INVALID"),
        ("newmtl M\nmap_Kd -zz 1 tex.png\n", "MTL_TEXTURE_OPTION_INVALID"),
        ("newmtl M\nmap_Kd nao_existe.png\n", "MTL_REFERENCE_MISSING"),
        ("newmtl M\nmap_Kd C:/tex.png\n", "MTL_PATH_NOT_PORTABLE"),
        ("newmtl M\nmap_Kd /tex.png\n", "MTL_PATH_NOT_PORTABLE"),
        ("newmtl M\nmap_Kd http://exemplo.com/t.png\n", "MTL_PATH_NOT_PORTABLE"),
        ("newmtl M\nmap_Kd ../fora.png\n", "MTL_PATH_NOT_CONFINED"),
        ("newmtl M\nmap_Kd \"\"\n", "MTL_PATH_EMPTY"),
        ("newmtl M\nmap_Kd a\x00b.png\n", "MTL_PATH_INVALID"),
    ],
)
def test_mtl_error_codes(tmp_path, content, code):
    (tmp_path.parent / "fora.png").write_bytes(b"x")
    (tmp_path / "tex.png").write_bytes(b"x")
    expect_code(lambda: validate_mtl_file(_mtl(tmp_path, content)), code)


def test_mtl_missing_and_empty(tmp_path):
    expect_code(lambda: validate_mtl_file(tmp_path / "nada.mtl"), "MTL_FILE_MISSING")
    report = validate_mtl_file(_mtl(tmp_path, "# vazio\n"))
    assert [item.code for item in report.warnings] == ["MTL_EMPTY"]
    assert json.loads(json.dumps(report.to_dict()))["materials"] == []


def test_mtl_root_override_confines_textures(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "shared.png").write_bytes(b"x")
    mtl = tmp_path / "sub" / "m.mtl"
    mtl.write_text("newmtl M\nmap_Kd ../shared.png\n", encoding="utf-8")
    assert validate_mtl_file(mtl, root=tmp_path).textures
    expect_code(lambda: validate_mtl_file(mtl), "MTL_PATH_NOT_CONFINED")


def test_mtl_invalid_encoding(tmp_path):
    path = tmp_path / "bad.mtl"
    path.write_bytes(b"newmtl Caf\xe9\n")
    expect_code(lambda: validate_mtl_file(path), "MTL_ENCODING_INVALID")


# ---------------------------------------------------------------------------
# Operador simulado e export_obj
# ---------------------------------------------------------------------------


class FakeObjOperator:
    def __init__(self, status=frozenset({"FINISHED"}), *, content=None, mtl=MTL_BASIC, properties=None, raises=None, texture=None):
        self.status = status
        self.content = content
        self.mtl = mtl
        self.properties = properties
        self.raises = raises
        self.texture = texture
        self.calls = []
        if properties is not None:
            self.get_rna_type = self._rna

    def _rna(self):
        return SimpleNamespace(properties=[SimpleNamespace(identifier=name) for name in ["rna_type", *self.properties]])

    def __call__(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.raises:
            raise self.raises
        if isinstance(self.status, (set, frozenset)) and "FINISHED" in self.status:
            path = Path(kwargs["filepath"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.content if self.content is not None else cube_obj(), encoding="utf-8")
            if self.mtl is not None:
                path.with_name("cube.mtl").write_text(self.mtl, encoding="utf-8")
            if self.texture:
                path.with_name(self.texture).write_bytes(b"png")
        return self.status


def fake_bpy(operator=None, *, has_operator=True):
    wm = SimpleNamespace()
    if has_operator:
        wm.obj_export = operator or FakeObjOperator()
    return SimpleNamespace(ops=SimpleNamespace(wm=wm))


ALL_PROPERTIES = [
    "filepath", "export_selected_objects", "export_animation", "forward_axis", "up_axis", "global_scale", "apply_modifiers",
    "export_eval_mode", "export_uv", "export_normals", "export_colors", "export_materials", "path_mode",
    "export_triangulated_mesh", "export_object_groups", "export_material_groups", "export_vertex_groups", "export_smooth_groups",
    "export_pbr_extensions", "apply_transform", "export_curves_as_nurbs",
]


def test_export_obj_runs_operator_validates_and_hashes(tmp_path):
    operator = FakeObjOperator(properties=ALL_PROPERTIES, texture="wood.png", mtl=MTL_BASIC + "map_Kd wood.png\n")
    target = tmp_path / "out" / "cube.obj"
    artifact = export_obj(target, bpy_module=fake_bpy(operator))
    assert artifact.format == "obj" and artifact.exporter == "bpy.ops.wm.obj_export"
    assert artifact.path == str(target.resolve())
    assert artifact.size_bytes == target.stat().st_size
    assert artifact.sha256 == hashlib.sha256(target.read_bytes()).hexdigest()
    assert sorted(Path(item).name for item in artifact.auxiliary_files) == ["cube.mtl", "wood.png"]
    options = operator.calls[0]
    assert options["export_selected_objects"] is True
    assert options["filepath"] == str(target.resolve())
    assert options["path_mode"] == "COPY" and options["export_pbr_extensions"] is True
    assert json.loads(json.dumps(artifact.to_dict()))["format"] == "obj"


def test_export_obj_selected_only_false_and_overrides(tmp_path):
    operator = FakeObjOperator(properties=ALL_PROPERTIES)
    export_obj(
        tmp_path / "cube.obj",
        selected_only=False,
        bpy_module=fake_bpy(operator),
        operator_options={"global_scale": 0.01, "export_uv": False},
    )
    options = operator.calls[0]
    assert options["export_selected_objects"] is False
    assert options["global_scale"] == 0.01 and options["export_uv"] is False


def test_export_obj_filters_defaults_by_rna_properties(tmp_path):
    limited = [name for name in ALL_PROPERTIES if name not in {"export_pbr_extensions", "apply_transform", "export_colors"}]
    operator = FakeObjOperator(properties=limited)
    export_obj(tmp_path / "cube.obj", bpy_module=fake_bpy(operator))
    sent = operator.calls[0]
    assert "export_pbr_extensions" not in sent and "apply_transform" not in sent and "export_colors" not in sent
    assert set(sent) <= set(limited)


def test_export_obj_without_introspection_sends_only_stable_defaults(tmp_path):
    operator = FakeObjOperator()
    export_obj(tmp_path / "cube.obj", bpy_module=fake_bpy(operator))
    sent = operator.calls[0]
    assert "export_pbr_extensions" not in sent and sent["forward_axis"] == "NEGATIVE_Z"


def test_export_obj_rejects_reserved_unknown_and_invalid_options(tmp_path):
    operator = FakeObjOperator(properties=ALL_PROPERTIES)
    bpy = fake_bpy(operator)
    with pytest.raises(ExportOptionError, match="controlada pelo exportador"):
        export_obj(tmp_path / "a.obj", bpy_module=bpy, operator_options={"filepath": "x"})
    with pytest.raises(ExportOptionError, match="não existe"):
        export_obj(tmp_path / "a.obj", bpy_module=bpy, operator_options={"opcao_inventada": True})
    with pytest.raises(ExportOptionError, match="dicionário"):
        export_obj(tmp_path / "a.obj", bpy_module=bpy, operator_options=["x"])
    with pytest.raises(ExportOptionError, match="inválido"):
        export_obj(tmp_path / "a.obj", bpy_module=bpy, operator_options={"": 1})
    assert operator.calls == []
    assert issubclass(ExportOptionError, ValueError) and issubclass(ExportOptionError, ExportError)


def test_export_obj_requires_obj_extension(tmp_path):
    with pytest.raises(ValueError, match="não corresponde a OBJ"):
        export_obj(tmp_path / "cube.fbx", bpy_module=fake_bpy())


@pytest.mark.parametrize("status", [set(), {"CANCELLED"}, {"RUNNING_MODAL"}, None, "FINISHED"])
def test_export_obj_requires_finished_status(tmp_path, status):
    operator = FakeObjOperator(status=status)
    with pytest.raises(ExportError, match="não concluiu"):
        export_obj(tmp_path / "cube.obj", bpy_module=fake_bpy(operator))
    assert not (tmp_path / "cube.obj").exists()


def test_export_obj_wraps_operator_exceptions(tmp_path):
    operator = FakeObjOperator(raises=RuntimeError("falha interna"))
    with pytest.raises(ExportError, match="falha interna"):
        export_obj(tmp_path / "cube.obj", bpy_module=fake_bpy(operator))


def test_export_obj_operator_unavailable(tmp_path):
    with pytest.raises(ExportError, match="indisponível"):
        export_obj(tmp_path / "cube.obj", bpy_module=fake_bpy(has_operator=False))
    with pytest.raises(ExportError, match="indisponível"):
        export_obj(tmp_path / "cube.obj", bpy_module=SimpleNamespace())


def test_export_obj_without_bpy_reports_actionable_error(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "bpy", None)
    with pytest.raises(ExportError, match="bpy indisponível"):
        export_obj(tmp_path / "cube.obj")


def test_export_obj_rejects_structurally_invalid_output(tmp_path):
    operator = FakeObjOperator(content="v 0 0 0\nf 1 2 3\n")
    with pytest.raises(ObjValidationError) as caught:
        export_obj(tmp_path / "cube.obj", bpy_module=fake_bpy(operator))
    assert caught.value.code == "OBJ_INDEX_OUT_OF_RANGE"


def test_export_obj_rejects_missing_texture_from_mtl(tmp_path):
    operator = FakeObjOperator(mtl=MTL_BASIC + "map_Kd ausente.png\n")
    with pytest.raises(ObjValidationError) as caught:
        export_obj(tmp_path / "cube.obj", bpy_module=fake_bpy(operator))
    assert caught.value.code == "MTL_REFERENCE_MISSING"


def test_export_obj_empty_selection_has_actionable_message(tmp_path):
    operator = FakeObjOperator(content="# Blender\n", mtl=None)
    with pytest.raises(ObjValidationError, match="escopo/seleção"):
        export_obj(tmp_path / "cube.obj", bpy_module=fake_bpy(operator))


# ---------------------------------------------------------------------------
# Introspecção de opções
# ---------------------------------------------------------------------------


def test_operator_property_names_variants():
    assert operator_property_names(lambda **kw: None) is None
    ok = SimpleNamespace(get_rna_type=lambda: SimpleNamespace(properties=[SimpleNamespace(identifier="a"), SimpleNamespace(identifier="rna_type")]))
    assert operator_property_names(ok) == frozenset({"a"})
    broken = SimpleNamespace(get_rna_type=lambda: (_ for _ in ()).throw(KeyError("x")))
    assert operator_property_names(broken) is None
    no_props = SimpleNamespace(get_rna_type=lambda: SimpleNamespace(properties=None))
    assert operator_property_names(no_props) is None
    empty = SimpleNamespace(get_rna_type=lambda: SimpleNamespace(properties=[SimpleNamespace(identifier="rna_type")]))
    assert operator_property_names(empty) is None


def test_default_options_include_versioned_only_when_supported():
    plain = default_obj_operator_options("x.obj")
    assert "export_pbr_extensions" not in plain and plain["export_selected_objects"] is True
    versioned = default_obj_operator_options("x.obj", selected_only=False, supported=frozenset({"export_pbr_extensions", "export_uv", "filepath"}))
    assert versioned["export_pbr_extensions"] is True and versioned["export_selected_objects"] is False
    assert set(versioned) == {"filepath", "export_selected_objects", "export_pbr_extensions", "export_uv"}
