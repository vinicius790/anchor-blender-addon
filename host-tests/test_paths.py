"""Segurança dos nomes e caminhos de saída."""

import pytest

from catalog_anchor.core.paths import confined_output_path, sanitize_basename


@pytest.mark.parametrize("name", ["../escape", "folder/name", "folder\\name", "C:\\temp\\file", "..", "CON"])
def test_unsafe_basenames_are_rejected(name):
    with pytest.raises(ValueError):
        sanitize_basename(name)


def test_basename_is_normalized_and_bounded():
    assert sanitize_basename("crate final v2") == "crate_final_v2"
    assert len(sanitize_basename("a" * 200)) == 120


def test_confined_output_path_stays_in_directory(tmp_path):
    result = confined_output_path(tmp_path, "asset.glb")
    assert result.parent == tmp_path.resolve()


def test_batch_labels_are_safe_and_collision_free():
    from catalog_anchor.core.paths import unique_sanitized_basenames

    names = unique_sanitized_basenames(["Batch A", "Batch_A", "../Unsafe", "CON"])
    assert len(names) == len(set(name.casefold() for name in names))
    assert all("/" not in name and "\\\\" not in name and ".." not in name for name in names)
    assert names[0] != names[1]


def test_truncated_basename_never_ends_with_windows_unsafe_punctuation():
    result = sanitize_basename("a" * 119 + ".x")
    assert len(result) == 119
    assert not result.endswith((".", " ", "_"))


def test_batch_labels_truncated_to_120_chars_never_end_with_unsafe_punctuation():
    from catalog_anchor.core.paths import unique_sanitized_basenames

    long_label = "a" * 119 + ".extension"
    names = unique_sanitized_basenames([long_label, "a" * 119, "b" * 118 + " _x"])
    assert all(not name.endswith((".", " ", "_")) for name in names)
    assert len({name.casefold() for name in names}) == len(names)
    assert all(sanitize_basename(name) == name for name in names)  # o que o exportador gravaria é idêntico


def test_batch_labels_with_many_collisions_terminate_with_unique_names():
    from catalog_anchor.core.paths import unique_sanitized_basenames

    labels = ["X"] * 40 + ["x__" + "0" * 8] * 3
    names = unique_sanitized_basenames(labels)
    assert len(names) == len(labels)
    assert len({name.casefold() for name in names}) == len(names)
