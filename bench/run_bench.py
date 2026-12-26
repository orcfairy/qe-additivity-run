#!/usr/bin/env python3
"""Run the fixed silicon PAW-PBE SCF benchmark under several thread settings.

The same input and pseudopotential (checked by SHA-256) are used on every host so
that wall times are directly comparable across cloud machines.
"""
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH = Path(__file__).resolve().parent
OUT = ROOT / "bench_results" / "latest.json"
PSEUDO = BENCH / "Si.pbe-n-kjpaw_psl.1.0.0.UPF"
PSEUDO_SHA = "8f630aadb55097e3b456a4a7c49b0aabafb5c4b8ef586ff15fe247f98361d39e"
INPUT = BENCH / "si2.scf.in"
PWX = Path(os.environ.get("HOME", "/home/runner")) / "qeinst" / "bin" / "pw.x"
WORK = Path(os.environ.get("HOME", "/home/runner")) / "bench_work"

# label, env overrides to set, env keys to unset, repeats, per-run timeout (s)
MODES = [
    ("omp1_openblas1", {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}, [], 3, 60),
    ("omp2_openblas1", {"OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "1"}, [], 3, 60),
    ("omp4_openblas1", {"OMP_NUM_THREADS": "4", "OPENBLAS_NUM_THREADS": "1"}, [], 3, 60),
    ("public_omp2_default_blas", {"OMP_NUM_THREADS": "2"},
     ["OPENBLAS_NUM_THREADS", "GOTO_NUM_THREADS", "MKL_NUM_THREADS"], 1, 120),
]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse(text):
    energies = re.findall(r"!\s+total energy\s*=\s*(-?[0-9.]+)\s+Ry", text)
    conv = re.search(r"convergence has been achieved in\s+(\d+)\s+iterations", text)
    timing = re.search(r"PWSCF\s*:\s*([0-9.]+)s CPU\s+([0-9.]+)s WALL", text)
    return {
        "energy_ry": float(energies[-1]) if energies else None,
        "scf_iterations": int(conv.group(1)) if conv else None,
        "qe_cpu_s": float(timing.group(1)) if timing else None,
        "qe_wall_s": float(timing.group(2)) if timing else None,
        "job_done": "JOB DONE" in text,
    }


def cpu_model():
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return "unknown"


def mem_kb():
    vals = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, _, rest = line.partition(":")
        vals[k] = rest.strip()
    return vals.get("MemTotal")


def run_mode(label, setenv, unsetenv, repeats, timeout_s):
    runs = []
    for i in range(1, repeats + 1):
        if WORK.exists():
            shutil.rmtree(WORK)
        WORK.mkdir(parents=True, exist_ok=True)
        shutil.copy2(INPUT, WORK / "si2.scf.in")
        shutil.copy2(PSEUDO, WORK / PSEUDO.name)
        outpath = WORK / f"out_{i}.txt"
        env = os.environ.copy()
        for key in unsetenv:
            env.pop(key, None)
        env.update(setenv)
        env["LD_LIBRARY_PATH"] = str(PWX.parent.parent / "lib")
        status = "ok"
        t0 = time.perf_counter()
        with open(outpath, "w") as out:
            try:
                proc = subprocess.run(
                    [str(PWX), "-in", "si2.scf.in"], cwd=WORK, env=env,
                    stdout=out, stderr=subprocess.STDOUT, timeout=timeout_s,
                )
                rc = proc.returncode
                if rc != 0:
                    status = f"rc={rc}"
            except subprocess.TimeoutExpired:
                rc = None
                status = f"timeout>{timeout_s}s"
        wall = time.perf_counter() - t0
        text = outpath.read_text(errors="replace")
        rec = {
            "repeat": i,
            "status": status,
            "wall_shell_s": round(wall, 3),
            "env": {k: env.get(k) for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                                              "GOTO_NUM_THREADS", "MKL_NUM_THREADS")},
        }
        rec.update(parse(text))
        runs.append(rec)
        print(json.dumps({"mode": label, **rec}, ensure_ascii=False), flush=True)
    good = [r["qe_wall_s"] for r in runs if r["status"] == "ok" and r["qe_wall_s"] is not None]
    shell = [r["wall_shell_s"] for r in runs if r["status"] == "ok"]
    return {
        "set_env": setenv,
        "unset_env": unsetenv,
        "runs": runs,
        "median_qe_wall_s": round(statistics.median(good), 3) if good else None,
        "median_shell_wall_s": round(statistics.median(shell), 3) if shell else None,
        "all_ok": len(good) == repeats,
    }


def main():
    result = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "repo_revision": os.environ.get("GITHUB_SHA"),
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "run_number": os.environ.get("GITHUB_RUN_NUMBER"),
        "runner": {
            "name": os.environ.get("RUNNER_NAME"),
            "os": os.environ.get("RUNNER_OS"),
            "image": os.environ.get("ImageOS"),
            "nproc": os.cpu_count(),
            "cpu_model": cpu_model(),
            "mem_total_kb": mem_kb(),
        },
        "input": {
            "file": "bench/si2.scf.in",
            "sha256": sha256(INPUT),
            "pseudo": PSEUDO.name,
            "pseudo_sha256": sha256(PSEUDO),
            "pseudo_sha256_match": sha256(PSEUDO) == PSEUDO_SHA,
        },
        "pw_x": str(PWX),
        "modes": {},
    }
    try:
        if not PWX.exists():
            raise FileNotFoundError(f"pw.x not found: {PWX}")
        if sha256(PSEUDO) != PSEUDO_SHA:
            raise RuntimeError("silicon pseudopotential SHA-256 mismatch")
        for args in MODES:
            label = args[0]
            result["modes"][label] = run_mode(*args)
    except Exception as exc:  # still persist a readable failure record
        result["error"] = repr(exc)
        print(f"ERROR: {exc!r}", file=sys.stderr)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(f"wrote {OUT}", flush=True)
    return 0 if "error" not in result else 1


if __name__ == "__main__":
    raise SystemExit(main())