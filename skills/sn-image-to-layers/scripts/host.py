"""Bootstrap the portable renderer in a writable cache, then run the host CLI."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
RUNTIME = HERE / "runtime"
REQUIREMENTS = RUNTIME / "requirements.txt"


def doctor(cache):
    """Report prerequisites without installing anything."""
    checks = []

    def add(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    python_ok = sys.version_info >= (3, 10)
    add("python", python_ok, sys.version.split()[0] + ("" if python_ok else " (need 3.10+)"))
    node = shutil.which("node")
    if not node:
        add("node", False, "not found on PATH; install Node.js 22+")
    else:
        raw = subprocess.run(
            [node, "--version"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        ).stdout.strip()
        try:
            major = int(raw.lstrip("v").split(".")[0])
        except ValueError:
            major = 0
        add("node", major >= 22, raw or "unknown version")
    npm = shutil.which("npm")
    add("npm", bool(npm), npm or "not found on PATH; needed by setup")
    try:
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache):
            pass
        add("cache", True, str(cache))
    except OSError as error:
        add("cache", False, f"{cache}: {error}")
    lock = (RUNTIME / "package-lock.json").read_bytes()
    version = hashlib.sha256(lock + REQUIREMENTS.read_bytes() + sys.executable.encode()).hexdigest()[:16]
    base = cache / version
    venv = base / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    ready = (base / "ready").exists() and venv.is_file()
    add("dependencies", ready, str(base) + ("" if ready else "; run host.py setup"))
    ok = all(check["ok"] for check in checks)
    print(json.dumps({
        "status": "ready" if ok else "missing",
        "checks": checks,
        "next": None if ok else "Fix the failing checks, then run host.py setup to install dependencies.",
    }, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def main():
    cache = Path(os.environ.get("LAYER_SKILL_CACHE", Path.home() / ".cache" / "sn-image-to-layers"))
    preference = cache / "interpreter.txt"
    if sys.argv[1:2] != ["setup"] and preference.is_file():
        configured = Path(preference.read_text().strip())
        if configured.is_file() and configured != Path(sys.executable):
            os.execv(configured, [str(configured), str(Path(__file__).resolve()), *sys.argv[1:]])
    if sys.argv[1:2] == ["doctor"]:
        raise SystemExit(doctor(cache))
    if sys.argv[1:2] == ["plan-prompt"]:
        # The planning rules are a bundled reference, not something the runtime builds.
        sys.stdout.buffer.write((HERE.parent / "references" / "planning.md").read_bytes())
        sys.stdout.buffer.flush()
        return
    if sys.version_info < (3, 10):
        raise SystemExit("Select Python 3.10 or newer for host.py.")
    if len(sys.argv) < 2 or sys.argv[1] in ("--help", "-h"):
        print("host.py doctor | setup | plan-prompt | prepare --input IMG --plan JSON --run NEW_DIR [--jobs N] | render-local --run DIR [--fonts DIR] [--jobs N] | tasks --run DIR | import --run DIR --batch JSON | finish --run DIR [--fonts DIR] [--jobs N] | editor --run DIR [--port N]")
        print("Local rendering defaults to min(available CPUs, pending script layers). Use --jobs N to set the layer limit.")
        return
    lock = (RUNTIME / "package-lock.json").read_bytes()
    version = hashlib.sha256(lock + REQUIREMENTS.read_bytes() + sys.executable.encode()).hexdigest()[:16]
    base = cache / version
    node = shutil.which("node")
    if not node:
        raise SystemExit("Install Node.js 22+ and place node and npm on PATH.")
    probe = subprocess.run([node, str(HERE / "host-options.cjs"), *sys.argv[1:]], stdout=subprocess.PIPE, text=True)
    if probe.returncode:
        raise SystemExit(probe.returncode)
    geometry_workers = int(probe.stdout)
    python = base / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if sys.argv[1] == "setup":
        verify = [str(python), "-c", "import PIL, fontTools, uharfbuzz, pathops, scipy, cv2, numpy"]
        if (base / "ready").exists() and python.is_file() and subprocess.call(verify) == 0:
            node_check = [node, "-e", "require('sharp');require('mathjax-full/js/mathjax.js')"]
            if subprocess.call(node_check, cwd=base) == 0:
                preference.write_text(sys.executable)
                print(f"Runtime ready: {base}")
                return
        base.mkdir(parents=True, exist_ok=True)
        lockdir = base / "setting-up"
        try:
            lockdir.mkdir()
        except FileExistsError:
            raise SystemExit(f"Setup is already running. After an interrupted installation remove {lockdir} and rerun setup.")
        try:
            (base / "ready").unlink(missing_ok=True)
            for name in ["package.json", "package-lock.json"]:
                shutil.copyfile(RUNTIME / name, base / name)
            npm = shutil.which("npm")
            if not npm:
                raise SystemExit("Install npm alongside Node.")
            subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=base, check=True)
            subprocess.run([sys.executable, "-m", "venv", str(base / "venv")], check=True)
            subprocess.run([str(python), "-m", "pip", "install", "-r", str(REQUIREMENTS)], check=True)
            subprocess.run(verify, check=True)
            (base / "ready").touch()
            preference.write_text(sys.executable)
        finally:
            lockdir.rmdir()
        print(f"Runtime ready: {base}")
        return
    if not (base / "ready").exists():
        raise SystemExit("Run host.py setup with the same Python and LAYER_SKILL_CACHE first.")
    # Keep the skill itself read-only. Node resolves installed packages in the parent cache.
    files = sorted(p for p in HERE.rglob("*") if p.is_file() and "__pycache__" not in p.parts and "node_modules" not in p.parts)
    digest = hashlib.sha256()
    for p in files:
        digest.update(p.relative_to(HERE).as_posix().encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    target = base / digest.hexdigest()[:20]
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=base) as temp:
            tree = Path(temp) / "scripts"
            shutil.copytree(HERE, tree, ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
            try:
                tree.rename(target)
            except OSError:
                if not target.is_dir():
                    raise
    if sys.argv[1] == "editor":
        parser = argparse.ArgumentParser()
        parser.add_argument("--run", type=Path, required=True)
        parser.add_argument("--port", type=int, default=0)
        options = parser.parse_args(sys.argv[2:])
        result = json.loads((options.run / "result.json").read_text())
        generation = options.run / "renders" / Path(result["output"]).name
        cmd = [str(python), str(target / "runtime/src/editor_server.py"), str(generation.resolve()),
               "--host", "127.0.0.1", "--port", str(options.port)]
        os.execve(python, cmd, dict(os.environ, TEXT_PYTHON=str(python)))
    env = dict(os.environ, TEXT_PYTHON=str(python), LAYER_SKILL_REVISION=target.name)
    if geometry_workers > 4:
        env.setdefault("UV_THREADPOOL_SIZE", str(geometry_workers))
    raise SystemExit(subprocess.call([node, str(target / "host.mjs"), *sys.argv[1:]], env=env))


if __name__ == "__main__":
    main()
