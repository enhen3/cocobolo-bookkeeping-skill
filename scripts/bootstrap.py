"""First-run runtime for ordinary families.

Prefer a Python 3.11+ the computer already has, including WorkBuddy's bundled
interpreter. Create a venv inside the household data directory and install
wheels only, trying Tsinghua, then Aliyun, then PyPI. Never install into the
system Python. If no suitable Python exists, stop unless the user has agreed
to a user-level python-build-standalone via uv, and keep that install inside
this skill's data directory.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

MIN = (3, 11)
MIRRORS = (
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://mirrors.aliyun.com/pypi/simple",
    "https://pypi.org/simple",
)
REQUIREMENTS = ("beancount==3.2.3", "pdfplumber==0.11.10", "openpyxl==3.1.5", "pillow==13.0.0")


def _version_tuple(text: str):
    parts = []
    for piece in text.strip().split("."):
        digits = ""
        for char in piece:
            if char.isdigit():
                digits += char
            else:
                break
        if not digits:
            return None
        parts.append(int(digits))
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def candidate_paths(data_dir: Path | None = None) -> list[Path]:
    """Host interpreters worth trying. The skill does not bundle Python."""
    home = Path.home()
    found = []
    env = os.environ.get("HOUSEHOLD_LEDGER_PYTHON")
    if env:
        found.append(Path(env))
    if data_dir is not None:
        standalone = Path(data_dir) / "python-standalone"
        if standalone.is_dir():
            matches = sorted(standalone.glob("**/python3")) + sorted(standalone.glob("**/python.exe"))
            found.extend(path for path in matches if "site-packages" not in str(path))
    workbuddy = home / ".workbuddy" / "binaries" / "python"
    if workbuddy.is_dir():
        found.extend(sorted(workbuddy.glob("versions/*/python.exe")))
        found.extend(sorted(workbuddy.glob("versions/*/bin/python3")))
        found.extend(sorted(workbuddy.glob("envs/*/bin/python3")))
        found.extend(sorted(workbuddy.glob("envs/*/Scripts/python.exe")))
    dsh = Path(os.environ.get("DSH_HOME") or (home / ".dsh"))
    if dsh.is_dir():
        found.extend(sorted(dsh.glob("dsh-runtimes/*/bin/python3")))
    kimi = home / "Library" / "Application Support" / "kimi-desktop"
    if kimi.is_dir():
        found.extend(sorted(kimi.glob("**/python*/bin/python3")))
    appdata = os.environ.get("APPDATA")
    if appdata and (Path(appdata) / "kimi-desktop").is_dir():
        found.extend(sorted((Path(appdata) / "kimi-desktop").glob("**/python.exe")))
    found.append(Path(sys.executable))
    for name in ("python3.13", "python3.12", "python3.11", "python3", "python"):
        located = shutil.which(name)
        if located:
            found.append(Path(located))
    unique = []
    seen = set()
    for path in found:
        key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def pip_command(
    python: Path,
    requirements: Path,
    index_url: str,
    *,
    constraints: Path | None = None,
) -> list[str]:
    command = [
        str(python), "-m", "pip", "install", "--disable-pip-version-check",
        "--only-binary=:all:", "-r", str(requirements),
    ]
    if constraints is not None:
        command.extend(["-c", str(constraints)])
    command.extend(["-i", index_url])
    return command


def discover(run=None, *, data_dir: Path | None = None) -> list[dict]:
    """Return usable interpreters. `run` is injectable for tests."""
    runner = run or _probe
    ready = []
    for path in candidate_paths(data_dir=data_dir):
        if not path.exists():
            continue
        version = runner(path)
        parsed = _version_tuple(version or "")
        if parsed and parsed >= MIN:
            ready.append({"path": str(path), "version": ".".join(map(str, parsed)), "origin": _origin(path)})
    return ready


def _origin(path: Path) -> str:
    text = str(path).replace("\\", "/").lower()
    if "python-standalone" in text:
        return "standalone"
    if ".workbuddy" in text:
        return "workbuddy"
    if "/.dsh/" in text or text.endswith("/.dsh"):
        return "deepseek-harness"
    if "kimi-desktop" in text:
        return "kimi"
    if Path(sys.executable) == path:
        return "current"
    return "path"


def _probe(path: Path) -> str | None:
    try:
        completed = subprocess.run(
            [str(path), "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"],
            check=False, capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def venv_python(venv: Path) -> Path:
    windows = venv / "Scripts" / "python.exe"
    if windows.exists() or os.name == "nt":
        return windows
    return venv / "bin" / "python"


def plan(data_dir: Path, *, consent_install_python: bool = False, discovered=None) -> dict:
    """Decide what to do. This function does not install anything."""
    found = discover(data_dir=Path(data_dir)) if discovered is None else list(discovered)
    venv = Path(data_dir) / ".skill-venv"
    if found:
        return {
            "action": "venv",
            "python": found[0]["path"],
            "version": found[0]["version"],
            "origin": found[0]["origin"],
            "venv": str(venv),
            "mirrors": list(MIRRORS),
            "only_binary": True,
            "packages": list(REQUIREMENTS),
            "consent_required": False,
        }
    if not consent_install_python:
        return {
            "action": "consent_required",
            "consent_required": True,
            "message": (
                "这台电脑上还没有能用的 Python 3.11 或更新版本。"
                "如果同意，我会只在家庭账单文件夹里装一个专供记账用的 Python，不改系统里的其他软件。"
                "需要联网。可以开始吗？"
            ),
        }
    return {
        "action": "install_python",
        "consent_required": False,
        "install_dir": str(Path(data_dir) / "python-standalone"),
        "venv": str(venv),
        "mirrors": list(MIRRORS),
        "only_binary": True,
        "packages": list(REQUIREMENTS),
        "message": "将用 uv 在家庭账单文件夹里安装 Python，不会改系统 Python。",
    }


def install_requirements(
    python: Path,
    requirements: Path,
    run,
    *,
    constraints: Path | None = None,
) -> dict:
    errors = []
    for mirror in MIRRORS:
        command = pip_command(python, requirements, mirror, constraints=constraints)
        completed = run(command)
        if completed == 0:
            return {"ok": True, "mirror": mirror, "command": command}
        errors.append({"mirror": mirror, "exit": completed})
    return {"ok": False, "tried": errors}


def ensure(
    data_dir: Path,
    requirements: Path,
    *,
    constraints: Path | None = None,
    consent_install_python: bool = False,
    run=None,
) -> dict:
    """Create the private venv and install wheels. `run` returns an exit code."""
    from ledger import safe_output
    data_dir = safe_output(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    if constraints is None:
        sibling = Path(requirements).resolve().parent / "constraints.txt"
        if sibling.is_file():
            constraints = sibling
    decision = plan(data_dir, consent_install_python=consent_install_python)
    if decision["action"] == "consent_required":
        return decision
    runner = run or _run
    if decision["action"] == "install_python":
        try:
            python = _install_standalone(Path(decision["install_dir"]), runner)
        except RuntimeError as exc:
            return {"action": "failed", "message": str(exc)}
        decision["python"] = str(python)
        decision["version"] = _probe(python)
    else:
        python = Path(decision["python"])
    venv = Path(decision["venv"])
    if not venv_python(venv).exists():
        code = runner([str(python), "-m", "venv", str(venv)])
        if code != 0:
            return {"action": "failed", "message": "没能在家庭账单文件夹里准备运行环境。不会改系统 Python。", "exit": code}
    target = venv_python(venv)
    marker = venv / ".requirements-sha"
    digest = _files_digest(requirements, constraints)
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == digest and _imports(target, runner):
        return {"action": "ready", "python": str(target), "mirror": "cached", "venv": str(venv)}
    installed = install_requirements(target, requirements, runner, constraints=constraints)
    if not installed["ok"]:
        return {"action": "failed", "message": "组件没能装上。已依次试过清华、阿里云和官方源。可以稍后再试。", "tried": installed["tried"]}
    if not _imports(target, runner):
        return {"action": "failed", "message": "组件已下载，但还不能导入。请把这段失败信息发给维护者，不要附带账单。"}
    marker.write_text(digest + "\n", encoding="utf-8")
    return {"action": "ready", "python": str(target), "mirror": installed["mirror"], "venv": str(venv)}


def _file_digest(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files_digest(requirements: Path, constraints: Path | None) -> str:
    import hashlib
    h = hashlib.sha256()
    h.update(Path(requirements).read_bytes())
    if constraints is not None and Path(constraints).is_file():
        h.update(b"\n--constraints--\n")
        h.update(Path(constraints).read_bytes())
    return h.hexdigest()


def _imports(python: Path, run) -> bool:
    code = (
        "import beancount, pdfplumber, openpyxl, PIL\n"
    )
    return run([str(python), "-c", code]) == 0


def standalone_command(uv: str) -> list[str]:
    return [uv, "python", "install", "3.12"]


def _run(command: list[str], env=None) -> int:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    completed = subprocess.run(command, check=False, env=merged)
    return completed.returncode


def _install_standalone(directory: Path, run) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    if not uv:
        uv_path = directory / ("uv.exe" if os.name == "nt" else "uv")
        if not uv_path.exists():
            raise RuntimeError("没有找到 uv，也还没有 Python。请先安装 uv 到当前用户，或在已有 Python 3.11 的电脑上使用。不会改系统 Python。")
        uv = str(uv_path)
    code = run(standalone_command(uv), {"UV_PYTHON_INSTALL_DIR": str(directory)})
    if code != 0:
        raise RuntimeError("uv 没能装上专供记账的 Python。")
    matches = sorted(directory.glob("**/python3")) + sorted(directory.glob("**/python.exe"))
    matches = [path for path in matches if "site-packages" not in str(path)]
    if not matches:
        raise RuntimeError("Python 装完了，但没有找到解释器。")
    return matches[-1]
