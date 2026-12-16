"""Núcleo de domínio puro — sem bpy, I/O ou dependências de engine."""

from .naming import ASSET_KIND, PREFIX_RULES, AssetKind, classify_name, validate_name
from .report import Issue, IssueLevel, ValidationReport
from .models import ObjectFact, SceneFacts, MaterialFact, TextureFact, CollectionFact
from .rules import validate_object, validate_scene_facts
from .manifest import ExportTarget, build_export_manifest, binary_output_name
from .migrations import migrate_manifest_v1_to_v2, migrate_manifest_v2_to_v3, migrate_manifest_to_latest
from .dependencies import ScopeResolution, resolve_export_scope
from .profiles import TargetProfile, get_profile
from .results import ExportArtifact, ExportResult, ExportStatus
from .paths import sanitize_basename, confined_output_path

__all__ = [
    "ASSET_KIND", "PREFIX_RULES", "AssetKind", "classify_name", "validate_name",
    "Issue", "IssueLevel", "ValidationReport", "ObjectFact", "SceneFacts",
    "MaterialFact", "TextureFact", "CollectionFact", "validate_object", "validate_scene_facts", "ExportTarget", "build_export_manifest",
    "binary_output_name", "migrate_manifest_v1_to_v2", "migrate_manifest_v2_to_v3", "migrate_manifest_to_latest", "ScopeResolution", "resolve_export_scope", "TargetProfile", "get_profile", "ExportArtifact", "ExportResult", "ExportStatus",
    "sanitize_basename", "confined_output_path",
]
