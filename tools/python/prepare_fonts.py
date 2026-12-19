#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

from font_modules import Plan, make_plan, process_font, trace
from font_sources import DEFAULT_SOURCES, ROOT, FontSource, read_sources, select_sources


def warn(message: str) -> None:
    print(f"::warning title=Font licensing::{message}")


def fetch(url: str, attempts: int = 3) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                return response.read()
        except Exception as exc:  # network error is reported after retries
            last = exc
            if attempt + 1 < attempts:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"failed to download from {urllib.parse.urlsplit(url).hostname}: {type(last).__name__}")


def resolve_and_load(source: FontSource) -> tuple[bytes, str]:
    if source.acquisition == "local":
        path = ROOT / source.source_location
        if not path.is_file():
            raise FileNotFoundError(path)
        return path.read_bytes(), source.source_location
    if source.acquisition == "direct":
        return fetch(source.source_location), source.source_location
    css = fetch(source.source_location).decode("utf-8", errors="replace")
    matches = re.findall(r"https://[^)\s]+\.ttf", css)
    if not matches:
        raise RuntimeError(f"no TTF URL found in Google Fonts CSS for {source.file}")
    resolved = matches[0]
    return fetch(resolved), resolved


def license_filename(font_file: str) -> str:
    name = Path(font_file).name
    stem = Path(name).stem
    if not stem or name in {".", ".."}:
        raise ValueError(f"invalid font filename for license derivation: {font_file!r}")
    return f"LICENSE-{stem}"


def write_license(font_file: str, license_url: str, target_dir: Path, cache: dict[str, bytes]) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    data = cache.get(license_url)
    if data is None:
        data = fetch(license_url)
        cache[license_url] = data
    (target_dir / license_filename(font_file)).write_bytes(data)


def review_status(source: FontSource) -> str:
    return "ok" if source.license is not None else "review-required:license"


MANIFEST = "font-manifest.tsv"
HEADER = ["file", "variant", "source_location", "resolved_location", "sha256", "size",
          "license", "review_status", "source_sha256", "source_size",
          "processors", "processing_config_sha256"]


def digest(data: bytes) -> tuple[str, str]:
    return hashlib.sha256(data).hexdigest(), str(len(data))


def check_manifest(fonts: Path, licenses: Path, plan: Plan, variant: str) -> None:
    expected = {source.file: (source, steps) for source, steps in plan}
    if set(expected) != {p.name for p in fonts.iterdir()}:
        raise ValueError("font directory differs from selected sources")
    if (licenses / MANIFEST).is_symlink():
        raise ValueError("linked manifest")
    with (licenses / MANIFEST).open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t", strict=True)
        if reader.fieldnames != HEADER:
            raise ValueError("invalid manifest header")
        for row in reader:
            name = row["file"]
            if name not in expected or None in row or None in row.values():
                raise ValueError(f"unexpected, incomplete or duplicate manifest entry: {name}")
            source, steps = expected.pop(name)
            path = fonts / name
            if not path.is_file() or path.is_symlink() or not path.stat().st_size:
                raise ValueError(f"invalid font file: {name}")
            final = digest(path.read_bytes())
            raw = row["source_sha256"], row["source_size"]
            if not re.fullmatch("[0-9a-f]{64}", raw[0]) or not re.fullmatch("[1-9][0-9]*", raw[1]):
                raise ValueError(f"invalid source digest or size: {name}")
            if source.acquisition == "local" and raw != digest((ROOT / source.source_location).read_bytes()):
                raise ValueError(f"local source mismatch: {name}")
            if not steps and raw != final:
                raise ValueError(f"pass-through mismatch: {name}")
            if source.acquisition == "google-css":
                resolved = row["resolved_location"]
                if not re.fullmatch(r"https://[^\s)]+\.ttf", resolved):
                    raise ValueError(f"invalid resolved location: {name}")
            else:
                resolved = source.source_location
            values = [name, variant, source.source_location, resolved, *final,
                      source.license or "REVIEW_REQUIRED", review_status(source), *raw, *trace(steps)]
            for key, value in zip(HEADER, values, strict=True):
                if row[key] != value:
                    raise ValueError(f"manifest {key} mismatch: {name}")
            if source.license:
                text = licenses / license_filename(name)
                if not text.is_file() or text.is_symlink() or not text.stat().st_size:
                    raise ValueError(f"missing or empty license: {text.name}")
    if expected:
        raise ValueError(f"missing manifest entries: {sorted(expected)}")


def check_outputs(sources: list[FontSource], selected: list[FontSource],
                  fonts: Path, licenses: Path) -> set[str]:
    """Reject overlapping trees before creating directories or cleaning old files."""
    if fonts.is_relative_to(licenses) or licenses.is_relative_to(fonts):
        raise ValueError("font and license outputs must be separate")
    protected = set()
    local = [s for s in sources if s.acquisition == "local"]
    for source in local:
        asset = ROOT / source.source_location
        if source in selected and not asset.is_file():
            raise ValueError(f"missing local source {asset}")
        for path in (asset.absolute(), asset.resolve()):
            if path.is_relative_to(licenses):
                raise ValueError(f"licenses overlap local source {asset}")
            if path.is_relative_to(fonts):
                if (source not in selected or source.processors or path != fonts / source.file
                        or asset.is_symlink()):
                    raise ValueError(f"font output overlaps local source {asset}")
                protected.add(source.file)
    for folder in (fonts, licenses):
        if not folder.exists():
            continue
        for path in folder.iterdir():
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink > 1:
                raise ValueError(f"unexpected output directory, link or alias: {path}")
    return protected


def publish(staged: Path, output: Path, skip: set[str]) -> None:
    for old in output.iterdir():
        if old.is_file() and not (staged / old.name).exists():
            old.unlink()
    for new in staged.iterdir():
        if new.name not in skip:
            os.replace(new, output / new.name)


def prepare(args) -> None:
    sources = read_sources(args.sources)
    plan = make_plan(args.sources, args.variant, sources)
    if not plan:
        raise ValueError(f"no sources for {args.variant}")
    fonts, licenses = args.font_dir.resolve(), args.licenses_output.resolve()
    protected = check_outputs(sources, [s for s, _ in plan], fonts, licenses)
    fonts.mkdir(parents=True, exist_ok=True)
    licenses.mkdir(parents=True, exist_ok=True)
    with (tempfile.TemporaryDirectory(dir=fonts, prefix=".stage-") as font_tmp,
          tempfile.TemporaryDirectory(dir=licenses, prefix=".stage-") as license_tmp):
        staged, texts = Path(font_tmp), Path(license_tmp)
        rows = []
        cache = {}
        for source, steps in plan:
            print(f"Preparing {source.file}")
            raw, resolved = resolve_and_load(source)
            if not raw or raw.startswith(b"version https://git-lfs.github.com/spec/"):
                raise ValueError(f"{source.file}: empty source or LFS pointer")
            data, records = process_font(raw, source.file, steps, args.variant, args.env_dir)
            (staged / source.file).write_bytes(data)
            status = review_status(source)
            if source.license:
                write_license(source.file, source.license, texts, cache)
            else:
                warn(f"{source.file}: {status}. Add a reviewed license URL before a public release.")
            rows.append([source.file, args.variant, source.source_location, resolved,
                         *digest(data), source.license or "REVIEW_REQUIRED", status,
                         *digest(raw), *trace([record.step for record in records])])

        with (texts / MANIFEST).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
            writer.writerow(HEADER)
            writer.writerows(rows)
        try:
            check_manifest(staged, texts, plan, args.variant)
        except (ValueError, OSError, csv.Error) as exc:
            raise RuntimeError(f"pre-publication validation failed: {exc}") from exc

        # Individual replacements are atomic. Invalidate the old completion
        # marker before touching any published file, then commit the TSV last.
        manifest = licenses / MANIFEST
        manifest.unlink(missing_ok=True)
        publish(staged, fonts, protected)
        publish(texts, licenses, {MANIFEST})
        os.replace(texts / MANIFEST, manifest)
    print(f"Prepared {len(rows)} fonts; manifest: {manifest}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare UFS bundled fonts and build-specific license manifest")
    parser.add_argument("--variant", choices=["colrv1", "cbdt"], required=True)
    parser.add_argument("--sources", type=Path, default=DEFAULT_SOURCES)
    parser.add_argument("--font-dir", type=Path, default=ROOT / "module/system/fonts")
    parser.add_argument("--licenses-output", type=Path, default=ROOT / "module/META-INF/licenses")
    parser.add_argument("--env-dir", type=Path)
    try:
        prepare(parser.parse_args())
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f"font preparation failed: {exc}") from exc


if __name__ == "__main__":
    main()
