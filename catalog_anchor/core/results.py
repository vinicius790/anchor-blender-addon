"""Resultados tipados das operações de exportação (núcleo sem Blender)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .report import Issue, ValidationReport


class ExportStatus(str, Enum):
    SUCCESS = "success"
    SUCCESS_WITH_WARNINGS = "success_with_warnings"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PARTIAL = "partial"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class ExportArtifact:
    path: str
    format: str
    size_bytes: int
    sha256: str = ""
    auxiliary_files: tuple[str, ...] = ()
    exporter: str = "blender"

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "format": self.format,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "auxiliary_files": list(self.auxiliary_files),
            "exporter": self.exporter,
        }


@dataclass
class ExportResult:
    success: bool
    status: ExportStatus
    target: str
    profile: str
    output_files: list[str] = field(default_factory=list)
    manifest_path: str | None = None
    artifacts: list[ExportArtifact] = field(default_factory=list)
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    validation_report: ValidationReport = field(default_factory=ValidationReport)
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "status": self.status.value,
            "target": self.target,
            "profile": self.profile,
            "output_files": list(self.output_files),
            "manifest_path": self.manifest_path,
            "artifacts": [item.to_dict() for item in self.artifacts],
            "errors": [item.to_dict() for item in self.errors],
            "warnings": [item.to_dict() for item in self.warnings],
            "validation_report": self.validation_report.to_dict(),
            "message": self.message,
        }
