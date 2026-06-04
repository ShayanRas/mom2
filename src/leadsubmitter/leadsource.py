# src/leadsubmitter/leadsource.py
import csv
import json
import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Iterator

from .models import LeadRecord


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


class LeadSource(ABC):
    @abstractmethod
    def fetch(self) -> Iterator[LeadRecord]:
        """Yield normalized lead records. Implementations must not raise on a single bad row."""


class FileLeadSource(LeadSource):
    """Reads *.csv and *.jsonl from a drop directory, then moves consumed files aside."""

    def __init__(self, leads_dir, processed_dir):
        self.leads_dir = Path(leads_dir)
        self.processed_dir = Path(processed_dir)

    def fetch(self) -> Iterator[LeadRecord]:
        self.processed_dir.mkdir(parents=True, exist_ok=True)
        for path in sorted(self.leads_dir.glob("*")):
            if path.suffix.lower() not in {".csv", ".jsonl"}:
                continue
            yield from self._read_file(path)
            shutil.move(str(path), str(self.processed_dir / path.name))

    def _read_file(self, path: Path) -> Iterator[LeadRecord]:
        if path.suffix.lower() == ".csv":
            for row in csv.DictReader(path.open(newline="", encoding="utf-8-sig")):
                yield LeadRecord(
                    first_name=(row.get("first_name") or "").strip(),
                    email=(row.get("email") or "").strip(),
                    consent=_as_bool(row.get("consent")),
                    source_id=(row.get("source_id") or None),
                )
        else:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                yield LeadRecord(
                    first_name=(obj.get("first_name") or "").strip(),
                    email=(obj.get("email") or "").strip(),
                    consent=_as_bool(obj.get("consent")),
                    source_id=obj.get("source_id"),
                )
