#!/usr/bin/env python3
"""Resolve trusted, explicitly bound build-time font processors."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from font_sources import (
    DEFAULT_SOURCES, ROOT, FontSource, checked_id, checked_options, read_sources, select_sources,
)

BASE = Path(__file__).resolve().with_name("requirements-font-processing.txt")
VARIANTS = ("cbdt", "colrv1")


@dataclass(frozen=True)
class Module:
    id: str
    version: str
    description: str
    runtime: str
    directory: Path
    entry: Path
    timeout: int
    requirements: Path | None


@dataclass(frozen=True)
class Step:
    module: Module
    options: dict


Plan = list[tuple[FontSource, list[Step]]]


def module_file(directory: Path, name: str) -> Path:
    relative = PureWindowsPath(name)
    if relative.anchor or ".." in relative.parts or "\\" in name or ":" in name or "\0" in name:
        raise SystemExit(f"{directory}: invalid relative path {name!r}")
    path = (directory / name).resolve()
    if not path.is_relative_to(directory) or not path.is_file():
        raise SystemExit(f"{directory}: missing or unsafe file {name!r}")
    return path


def load_module(sources: Path, identifier: str) -> Module:
    checked_id(identifier, str(sources))
    root = sources.resolve().parent / "modules"
    directory = root / identifier
    if (not directory.is_dir() or directory.resolve() != directory
            or directory.resolve().name != identifier):
        raise SystemExit(f"{sources}: missing or unsafe module directory {directory}")
    path = module_file(directory, "module.toml")
    module_file(directory, "README.md")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"{path}: {exc}") from exc
    fields = {"schema", "id", "version", "description", "runtime", "entrypoint", "timeout_seconds"}
    if fields != data.keys():
        raise SystemExit(f"{path}: missing or unknown fields {sorted(fields ^ data.keys())}")
    if type(data["schema"]) is not int or data["schema"] != 1 or data["id"] != identifier:
        raise SystemExit(f"{path}: expected schema = 1 and id = {identifier!r}")
    for key in ("description", "entrypoint", "version"):
        if not isinstance(data[key], str) or not data[key].strip():
            raise SystemExit(f"{path}: invalid {key}")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", data["version"]):
        raise SystemExit(f"{path}: invalid version")
    if data["runtime"] not in ("python", "fontforge"):
        raise SystemExit(f"{path}: invalid runtime")
    if type(data["timeout_seconds"]) is not int or data["timeout_seconds"] <= 0:
        raise SystemExit(f"{path}: invalid timeout_seconds")
    entry = module_file(directory, data["entrypoint"])
    if entry.suffix != ".py" or not data["entrypoint"].endswith(".py"):
        raise SystemExit(f"{path}: entrypoint must be a .py file")
    req = directory / "requirements.txt"
    private = module_file(directory, req.name) if req.exists() or req.is_symlink() else None
    if private and data["runtime"] == "fontforge":
        raise SystemExit(f"{path}: use a python entry to run FontForge scripts with private dependencies")
    return Module(identifier, data["version"], data["description"], data["runtime"],
                  directory, entry, data["timeout_seconds"], private)


def make_plan(path: Path, variant: str, sources: list[FontSource] | None = None) -> Plan:
    selected = select_sources(read_sources(path) if sources is None else sources, variant)
    modules = {}
    plan = []
    for source in selected:
        steps = []
        for binding in source.processors:
            if binding.id not in modules:
                modules[binding.id] = load_module(path, binding.id)
            steps.append(Step(modules[binding.id], binding.options))
        plan.append((source, steps))
    return plan


def trace(steps: list[Step]) -> tuple[str, str]:
    payload = [{"id": s.module.id, "version": s.module.version, "options": s.options} for s in steps]
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    return (",".join(f"{s.module.id}@{s.module.version}" for s in steps), hashlib.sha256(raw).hexdigest())


def interpreter(directory: Path) -> Path:
    return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def private_marker(module: Module, env_dir: Path | None) -> Path:
    if env_dir is None or env_dir.resolve().is_relative_to(ROOT / "module"):
        raise RuntimeError("private dependencies require --env-dir outside module/")
    return env_dir.resolve() / (module.id + ".env")


def identity(module: Module) -> str:
    assert module.requirements
    return hashlib.sha256(json.dumps([
        str(module.directory), module.version, sys.version, sys.executable,
        BASE.read_text(encoding="utf-8"), module.requirements.read_text(encoding="utf-8"),
    ]).encode()).hexdigest()


def command(module: Module, env_dir: Path | None) -> list[str]:
    if module.runtime == "fontforge":
        return ["fontforge", "-lang=py", "-script"]
    if not module.requirements:
        return [sys.executable]
    marker = private_marker(module, env_dir)
    name = marker.read_text(encoding="ascii") if marker.is_file() else ""
    directory = marker.parent / name
    if (not name.startswith(identity(module) + "-") or directory.parent != marker.parent
            or directory.resolve() != directory or not interpreter(directory).is_file()):
        raise RuntimeError(f"missing or outdated private environment for {module.id}; run install")
    return [str(interpreter(directory))]


def install_private(module: Module, env_dir: Path) -> None:
    marker = private_marker(module, env_dir)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.unlink(missing_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=identity(module) + "-", dir=marker.parent))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            execute([sys.executable, "-m", "venv", str(directory)], work, 180)
            execute([str(interpreter(directory)), "-m", "pip", "install", "-r", str(BASE),
                     "-r", str(module.requirements)], work, 600, install=True)
        marker.write_text(directory.name, encoding="ascii")
    except BaseException:
        shutil.rmtree(directory)
        raise


def selected_modules(plan: Plan) -> list[Module]:
    return list({s.module.id: s.module for _, steps in plan for s in steps}.values())


def install(plan: Plan, env_dir: Path) -> None:
    from importlib.metadata import version

    try:
        import fontTools
        import pathops

        for line in BASE.read_text(encoding="utf-8").splitlines():
            package, pin = line.split("==")
            if version(package) != pin:
                raise RuntimeError(f"expected {line}")
    except (ImportError, ValueError, RuntimeError) as exc:
        raise RuntimeError(f"base dependency check failed; install {BASE}: {exc}") from exc
    for module in selected_modules(plan):
        if module.runtime == "fontforge" and not shutil.which("fontforge"):
            raise RuntimeError(f"{module.id}: FontForge CLI missing")
        if module.requirements:
            print(f"Installing {module.id}@{module.version}")
            try:
                install_private(module, env_dir)
            except (OSError, RuntimeError) as exc:
                raise RuntimeError(f"{module.id}: dependency preparation failed: {exc}") from exc


def environment(work: Path) -> dict[str, str]:
    allowed = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR"):
        env[key] = str(work)
    env.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1")
    return env


def wait_windows(proc: subprocess.Popen, timeout: int) -> None:
    # A venv launcher may itself start Python as a child. Keep its entire tree
    # in a job so descendants cannot hold the temporary directory open.
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
    try:
        if not job or not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(proc._handle)):
            if proc.poll() is None:
                raise ctypes.WinError(ctypes.get_last_error())
            return
        try:
            proc.stdin.close()
            proc.wait(timeout=timeout)
        finally:
            if not kernel.TerminateJobObject(job, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION.ActiveProcesses
            info = (wintypes.DWORD * 12)()
            for _ in range(200):
                if not kernel.QueryInformationJobObject(job, 1, info, ctypes.sizeof(info), None):
                    raise ctypes.WinError(ctypes.get_last_error())
                if not info[10]:
                    break
                time.sleep(0.01)
    finally:
        if job:
            kernel.CloseHandle(job)
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def execute(argv: list[str], work: Path, timeout: int, *, install=False) -> str:
    with tempfile.TemporaryFile() as log:
        stdin = subprocess.DEVNULL
        if os.name == "nt":
            # A Windows venv launcher can spawn before AssignProcessToJobObject.
            # Gate the actual command on EOF from the parent after assignment.
            gate = ("import subprocess, sys; sys.stdin.read(); "
                    "sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL))")
            argv = [sys._base_executable, "-I", "-S", "-c", gate, *argv]
            stdin = subprocess.PIPE
        proc = subprocess.Popen(argv, cwd=work, shell=False, env=environment(work),
                                stdin=stdin, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=os.name != "nt")
        timed_out = False
        try:
            if os.name == "nt":
                wait_windows(proc, timeout)
            else:
                try:
                    proc.wait(timeout=timeout)
                finally:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
        except subprocess.TimeoutExpired:
            timed_out = True
        log.seek(max(0, log.tell() - 4096))
        diagnostic = log.read().decode("utf-8", "replace").strip()
    if install:
        # Pip may echo authenticated URLs. Report only the failure category.
        diagnostic = "dependency conflict" if "ResolutionImpossible" in diagnostic else "check requirements"
    else:
        diagnostic = re.sub(r"(https?://)[^/\s@]+@", r"\1[redacted]@", diagnostic)
        diagnostic = re.sub(r"(?i)((?:token|password|secret|bearer)[=:\s]+)\S+", r"\1[redacted]", diagnostic)
    if timed_out:
        raise RuntimeError(f"timeout after {timeout}s: {diagnostic}")
    if proc.returncode:
        raise RuntimeError(f"exit {proc.returncode}: {diagnostic}")
    return diagnostic


def inspect_font(data: bytes) -> tuple:
    from fontTools.pens.basePen import NullPen
    from fontTools.ttLib import TTFont

    with TTFont(io.BytesIO(data), lazy=False, checkChecksums=2) as font:
        names = font.getGlyphOrder()
        cmap = font.getBestCmap()
        if not names or len(names) != font["maxp"].numGlyphs or not cmap:
            raise ValueError("missing glyphs or Unicode mapping")
        known = set(names)
        for table in font["cmap"].tables:
            if table.isUnicode() and set(table.cmap.values()) - known:
                raise ValueError("invalid glyph reference")
        metrics = font["hmtx"].metrics
        glyphs = font.getGlyphSet()
        pen = NullPen()
        for name in names:
            if name not in metrics:
                raise ValueError(f"missing horizontal metrics for {name}")
            glyphs[name].draw(pen)
        return font.sfntVersion, font.flavor, tuple(t for t in ("glyf", "CFF ", "CFF2") if t in font)


@contextmanager
def step_directory():
    # Windows can release cwd handles slightly after process termination.
    work = Path(tempfile.mkdtemp(prefix="ufs-step-")).resolve()
    try:
        yield work
    finally:
        for attempt in range(51):
            try:
                shutil.rmtree(work)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) != 32 or attempt == 50:
                    raise
                time.sleep(0.02)


def run_step(data: bytes, filename: str, step: Step, env_dir: Path | None) -> tuple[bytes, str]:
    module = step.module
    with step_directory() as work:
        source = work / ("input" + Path(filename).suffix)
        output = work / ("output" + source.suffix)
        options = work / "options.json"
        source.write_bytes(data)
        options.write_text(json.dumps(step.options, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        argv = command(module, env_dir) + [str(module.entry), "--input", str(source),
                                          "--output", str(output), "--options-json", str(options)]
        # Some Windows FontForge builds decode UTF-8 argv using the ANSI code page.
        # Keep the real __file__ and argv even when the checkout path is non-ASCII.
        if module.runtime == "fontforge" and os.name == "nt" and not str(module.entry).isascii():
            shim = work / "launch.py"
            shim.write_text("import runpy, sys\n"
                            f"sys.argv[0] = {ascii(str(module.entry))}\n"
                            f"sys.path.insert(0, {ascii(str(module.entry.parent))})\n"
                            "runpy.run_path(sys.argv[0], run_name='__main__')\n", encoding="ascii")
            argv[3] = str(shim)
        log = execute(argv, work, module.timeout)
        try:
            if (output.is_symlink() or not output.is_file() or not output.stat().st_size
                    or output.stat().st_nlink != 1 or output.samefile(source)):
                raise ValueError("missing, empty, linked or aliased output")
            result = output.read_bytes()
            if inspect_font(data) != inspect_font(result):
                raise ValueError("font container changed")
        except Exception as exc:
            raise RuntimeError(f"exit 0, font validation failed: {exc} {log}") from exc
        return result, log


@dataclass(frozen=True)
class Record:
    step: Step
    input_size: int
    output_size: int
    elapsed: float
    log: str


def process_font(data: bytes, filename: str, steps: list[Step], variant: str,
                 env_dir: Path | None = None) -> tuple[bytes, list[Record]]:
    records = []
    for index, step in enumerate(steps, 1):
        m = step.module
        label = f"{filename} ({variant}) step {index} {m.id}@{m.version} [{m.runtime}]"
        start = time.monotonic()
        try:
            result, log = run_step(data, filename, step, env_dir)
        except Exception as exc:
            raise RuntimeError(f"{label} failed after {time.monotonic()-start:.2f}s: {exc}") from exc
        elapsed = time.monotonic() - start
        records.append(Record(step, len(data), len(result), elapsed, log))
        print(f"{label} {len(data)} -> {len(result)} bytes ({elapsed:.2f}s) {log}")
        data = result
    return data, records


def test_modules(plan: Plan, env_dir: Path) -> None:
    for module in selected_modules(plan):
        tests = module.directory / "tests"
        if tests.is_dir():
            if tests.resolve() != tests:
                raise ValueError(f"unsafe test path {tests}")
            python = command(module, env_dir)[0] if module.requirements else sys.executable
            with tempfile.TemporaryDirectory() as tmp:
                print(module.id, execute([python, "-m", "unittest", "discover", "-s", str(tests)],
                                         Path(tmp).resolve(), module.timeout))


def debug(args) -> None:
    if args.output.is_symlink() or args.input.resolve() == args.output.resolve() or (
            args.output.exists() and args.input.samefile(args.output)):
        raise ValueError("output must not alias input")
    options = checked_options(json.loads(args.options_json.read_text(encoding="utf-8")), str(args.options_json))
    step = Step(load_module(args.sources, args.id), options)
    data, _ = process_font(args.input.read_bytes(), args.input.name, [step], "debug", args.env_dir)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        path = Path(tmp) / "result"
        path.write_bytes(data)
        os.replace(path, args.output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, default=DEFAULT_SOURCES)
    subs = parser.add_subparsers(dest="action", required=True)
    for action in ("list", "validate", "plan", "install", "test", "run"):
        sub = subs.add_parser(action)
        sub.add_argument("--sources", type=Path, default=argparse.SUPPRESS)
        if action in ("plan", "install", "test"):
            sub.add_argument("--variant", choices=VARIANTS, required=True)
        if action in ("install", "test", "run"):
            sub.add_argument("--env-dir", type=Path, required=True)
        if action == "run":
            sub.add_argument("--id", required=True)
            for key in ("--input", "--output", "--options-json"):
                sub.add_argument(key, type=Path, required=True)
    args = parser.parse_args()
    if args.action == "list":
        for path in sorted((args.sources.parent / "modules").glob("*/module.toml")):
            m = load_module(args.sources, path.parent.name)
            print(m.id, m.version, m.runtime, m.description)
    elif args.action == "validate":
        for variant in VARIANTS:
            plan = make_plan(args.sources, variant)
            print(f"{variant}: {len(plan)} fonts, {len(selected_modules(plan))} modules")
    elif args.action == "run":
        debug(args)
    else:
        plan = make_plan(args.sources, args.variant)
        if args.action == "install":
            install(plan, args.env_dir)
        elif args.action == "test":
            test_modules(plan, args.env_dir)
        else:
            print("Base:", BASE.read_text(encoding="utf-8").splitlines())
            for source, steps in plan:
                print(source.file)
                for i, step in enumerate(steps, 1):
                    m = step.module
                    print(f"  {i}. {m.id}@{m.version} ({m.runtime})")
            for m in selected_modules(plan):
                if m.requirements:
                    print(f"Private: {m.id} -r {m.requirements}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
