"""Result files of the model-driven suites: one immutable JSON file per area and run."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

RESULTS = Path(__file__).resolve().parents[1] / "results"


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text)


def summarise(rows: list[dict[str, Any]], *, by: str = "variant") -> dict[str, Any]:
    """Pass counts per variant and per tag within a variant (skipped rows are not counted)."""
    out: dict[str, Any] = {}
    for row in rows:
        if row.get("skipped"):
            continue
        cell = out.setdefault(row.get(by, "all"), {"passed": 0, "cases": 0, "by_tag": {}})
        cell["cases"] += 1
        cell["passed"] += bool(row["passed"])
        for tag in row.get("tags", []):
            t = cell["by_tag"].setdefault(tag, {"passed": 0, "cases": 0})
            t["cases"] += 1
            t["passed"] += bool(row["passed"])
    return out


def write_result(
    area: str,
    label: str,
    meta: dict[str, Any],
    rows: list[dict[str, Any]],
    directory: Path | None = None,
) -> Path:
    target = directory or RESULTS
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{area}-{slug(label)}.json"
    try:
        rev = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False
        ).stdout.strip()
    except OSError:
        rev = ""
    body = {
        "area": area,
        "label": label,
        "written_at": datetime.now(UTC).isoformat(),
        "python": sys.version.split()[0],
        "git": rev,
        **meta,
        "summary": summarise(rows),
        "rows": rows,
    }
    with path.open("x", encoding="utf-8") as fh:
        json.dump(body, fh, indent=1, default=str, ensure_ascii=False)
    return path


class ResultCheckpoint:
    """Atomically persist a model-driven run after each completed case.

    Reusing the same area and label resumes an interrupted run. A case is marked complete only
    when all of its rows have been produced, so an interruption within a case safely reruns it.
    """

    def __init__(
        self,
        area: str,
        label: str,
        meta: dict[str, Any],
        directory: Path | None = None,
    ) -> None:
        target = directory or RESULTS
        target.mkdir(parents=True, exist_ok=True)
        self.path = target / f"{area}-{slug(label)}.json"
        self.area = area
        self.label = label
        self.meta = meta
        self.rows: list[dict[str, Any]] = []
        self.completed: set[str] = set()
        self.status = "running"
        if self.path.exists():
            body = json.loads(self.path.read_text(encoding="utf-8"))
            if body.get("area") != area or body.get("label") != label:
                raise ValueError(f"checkpoint identity does not match {self.path}")
            changed = [key for key, value in meta.items() if body.get(key) != value]
            if changed:
                raise ValueError(
                    f"checkpoint configuration changed for {', '.join(changed)}; use a new label"
                )
            self.rows = list(body.get("rows", []))
            recorded = body.get("completed_case_ids")
            self.completed = (
                set(recorded)
                if isinstance(recorded, list)
                else {str(row["id"]) for row in self.rows if "id" in row}
            )
            self.status = body.get("status", "complete")
        else:
            self._write()

    def add_case(self, case_id: str, rows: list[dict[str, Any]]) -> None:
        """Add all rows for one case and atomically checkpoint them."""
        if case_id in self.completed:
            return
        if not rows or any(str(row.get("id")) != case_id for row in rows):
            raise ValueError("every checkpoint row must carry the completed case id")
        self.rows.extend(rows)
        self.completed.add(case_id)
        self.status = "running"
        self._write()

    def finish(self) -> Path:
        self.status = "complete"
        self._write()
        return self.path

    def _write(self) -> None:
        try:
            rev = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
        except OSError:
            rev = ""
        body = {
            "area": self.area,
            "label": self.label,
            "status": self.status,
            "written_at": datetime.now(UTC).isoformat(),
            "python": sys.version.split()[0],
            "git": rev,
            **self.meta,
            "completed_cases": len(self.completed),
            "completed_case_ids": sorted(self.completed),
            "summary": summarise(self.rows),
            "rows": self.rows,
        }
        temporary = self.path.with_suffix(self.path.suffix + f".{os.getpid()}.tmp")
        try:
            with temporary.open("w", encoding="utf-8") as fh:
                json.dump(body, fh, indent=1, default=str, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
