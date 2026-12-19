"""Static font selection and processor bindings. Standard library only."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCES = ROOT / "font-source/font-sources.toml"
VALID_VARIANTS = {"all", "colrv1", "cbdt"}
VALID_ACQUISITIONS = {"local", "direct", "google-css"}


@dataclass(frozen=True)
class Binding:
    id: str
    options: dict


def checked_id(value: object, where: str) -> str:
    if not isinstance(value, str) or not re.fullmatch("[a-z0-9][a-z0-9_-]{0,63}", value):
        raise SystemExit(f"{where}: invalid processor id {value!r}")
    return value


def checked_options(value: object, where: str) -> dict:
    if not isinstance(value, dict):
        raise SystemExit(f"{where}: options must be a JSON object")
    try:
        json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"{where}: invalid JSON options: {exc}") from exc
    return value


def parse_binding(item: object, where: str) -> Binding:
    if not isinstance(item, dict) or item.keys() - {"id", "options"}:
        raise SystemExit(f"{where}: expected a table with only id and optional options")
    return Binding(checked_id(item.get("id"), where), checked_options(item.get("options", {}), where))


@dataclass(frozen=True)
class FontSource:
    file: str
    acquisition: str
    source_location: str
    variant: str = "all"
    license: str | None = None
    processors: tuple[Binding, ...] = ()


def _required_string(item: dict[str, object], key: str, where: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SystemExit(f"{where} is missing non-empty {key}")
    return value.strip()


def _optional_string(item: dict[str, object], key: str, where: str) -> str | None:
    value = item.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise SystemExit(f"{where}.{key} must be a non-empty string")
    return value.strip()


def read_sources(path: Path) -> list[FontSource]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SystemExit(f"failed to read {path}: {exc}") from exc

    unknown_root = sorted(set(data) - {"schema", "fonts"})
    if unknown_root:
        raise SystemExit(f"{path}: unknown top-level keys: {', '.join(unknown_root)}")
    if type(data.get("schema")) is not int or data["schema"] not in (1, 2):
        raise SystemExit(f"{path}: unsupported or missing schema (expected 1 or 2)")

    raw_fonts = data.get("fonts")
    if not isinstance(raw_fonts, list) or not raw_fonts:
        raise SystemExit(f"{path}: expected one or more [[fonts]] entries")

    sources: list[FontSource] = []
    allowed = {
        "file",
        "variant",
        "acquisition",
        "source_location",
        "license",
        "processors",
    }
    for index, item in enumerate(raw_fonts, 1):
        if not isinstance(item, dict):
            raise SystemExit(f"{path}: fonts[{index}] must be a table")
        unknown = sorted(set(item) - allowed)
        if unknown:
            raise SystemExit(f"{path}: fonts[{index}] has unknown keys: {', '.join(unknown)}")

        where = f"{path}: fonts[{index}]"
        if data["schema"] == 1 and "processors" in item:
            raise SystemExit(f"{where}: upgrade to schema = 2 to use processors")
        bindings = item.get("processors", [])
        if not isinstance(bindings, list):
            raise SystemExit(f"{where}.processors must be an array")
        filename = _required_string(item, "file", where)
        if filename in {".", ".."} or any(c in filename for c in "/\\:\t\r\n\0"):
            raise SystemExit(f"{where}.file must be a plain filename")
        variant = _optional_string(item, "variant", where) or "all"
        acquisition = _required_string(item, "acquisition", where)
        if variant not in VALID_VARIANTS:
            raise SystemExit(f"{path}: fonts[{index}].variant has invalid value {variant!r}")
        if acquisition not in VALID_ACQUISITIONS:
            raise SystemExit(f"{path}: fonts[{index}].acquisition has invalid value {acquisition!r}")
        license_url = _optional_string(item, "license", where)
        if license_url is not None:
            try:
                _validate_license_url(license_url)
            except ValueError as exc:
                raise SystemExit(f"{path}: fonts[{index}].license: {exc}") from exc

        sources.append(
            FontSource(
                file=filename,
                processors=tuple(parse_binding(b, f"{where}.processors[{i}]")
                                 for i, b in enumerate(bindings, 1)),
                variant=variant,
                acquisition=acquisition,
                source_location=_required_string(item, "source_location", where),
                license=license_url,
            )
        )
    return sources


def select_sources(sources: list[FontSource], variant: str) -> list[FontSource]:
    selected = [source for source in sources if source.variant in {"all", variant}]
    by_file: dict[str, FontSource] = {}
    for source in selected:
        if source.file.casefold() in by_file:
            raise SystemExit(f"duplicate selected source for {source.file} ({variant})")
        by_file[source.file.casefold()] = source
    return list(by_file.values())


def _validate_license_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"license must be an HTTPS URL, got {url!r}")
