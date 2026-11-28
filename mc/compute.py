"""The compute desk: what runs on the farm's machines and on this PC, and the director's controls for this PC.

Controls: start or stop this PC's farm worker (TCG), start or stop the math lab's local jobs, and reserve cores for
math, which keeps the farm worker's processes off them so both labs always get CPU. Nothing changes on its own: the
farm's coordinator, queue and remote workers are only read, and every control is the director's click in the browser.
Configured under `compute` in the config: `worker_match`, `worker_start`, `worker_stop`, and `math_jobs` (each with
`name`, `lab`, `match`, `dir`, `logs`, `start`, `resumable`).
"""
from __future__ import annotations

import re
import subprocess
import threading
import time
from pathlib import Path

try:
    import psutil
except ImportError:  # the farm still shows; this PC's controls need psutil
    psutil = None


class Compute:
    def __init__(self, cfg, db):
        self.cfg, self.db = cfg, db
        self._cpu: tuple = (0.0, 0.0, [])  # when, total %, per-core %
        self._status: tuple = (0.0, None)  # when, the last full reading
        self._lock = threading.Lock()
        # psutil.cpu_percent keeps its baseline per thread, and requests are served from a pool of threads, so a thread's
        # first reading came back 0%. The percentages are computed here from CPU times instead, against one baseline.
        self._times = (psutil.cpu_times(), psutil.cpu_times(percpu=True)) if psutil else None

    @staticmethod
    def _busy(a, b) -> float | None:
        """Percent busy between two CPU-time samples; None when no time passed between them."""
        d = sum(b) - sum(a)
        return round(100 * max(0.0, min(1.0, 1 - (b.idle - a.idle) / d)), 1) if d > 0 else None

    def cpu(self) -> tuple:
        """This PC's CPU use, total and per core, since the previous reading (reused when under two seconds old, so many
        readers don't shrink the window to nothing)."""
        with self._lock:
            t, load, cores = self._cpu
            if time.time() - t < 2 and cores:
                return load, cores
            tot, per = psutil.cpu_times(), psutil.cpu_times(percpu=True)
            prev, self._times = self._times, (tot, per)
            new = self._busy(prev[0], tot) if prev else None
            per_new = [self._busy(x, y) for x, y in zip(prev[1], per)] if prev else []
            if new is not None and per_new and None not in per_new:
                load, cores = new, per_new
            self._cpu = (time.time(), load, cores)
            return load, cores

    @property
    def conf(self) -> dict:
        return self.cfg.get("compute") or {}

    def reserve(self) -> int:
        return int(self.db.get_state("math_reserve", 0) or 0)

    def _procs(self, needle: str) -> list:
        """Processes whose command line contains `needle` (the root of each job or worker)."""
        out = []
        for p in psutil.process_iter(["pid", "cmdline"]) if psutil and needle else []:
            try:
                if needle in " ".join(p.info["cmdline"] or []):
                    out.append(p)
            except Exception:  # noqa: BLE001 - processes come and go
                continue
        return out

    def _tree(self, roots: list) -> list:
        seen, out = set(), []
        for p in roots:
            try:
                family = [p] + p.children(recursive=True)
            except Exception:  # noqa: BLE001
                continue
            for q in family:
                if q.pid not in seen:
                    seen.add(q.pid)
                    out.append(q)
        return out

    def apply(self) -> None:
        """Keep the farm worker's whole process tree off the cores reserved for math (its new children inherit the mask;
        this runs every minute to catch a restarted worker)."""
        if not psutil:
            return
        n, cpus = self.reserve(), psutil.cpu_count() or 1
        allowed = list(range(cpus)) if n <= 0 else list(range(max(1, cpus - n)))
        for q in self._tree(self._procs(self.conf.get("worker_match", ""))):
            try:
                if q.cpu_affinity() != allowed:
                    q.cpu_affinity(allowed)
            except Exception:  # noqa: BLE001 - a process that just ended
                continue

    def status(self, max_age: float = 0) -> dict:
        """This PC and its jobs. A full reading takes about a second (every process's command line, the jobs' logs):
        frequent readers like the work queue pass `max_age` to reuse a recent one."""
        if max_age and self._status[1] is not None and time.time() - self._status[0] < max_age:
            return self._status[1]
        out = self._read()
        self._status = (time.time(), out)
        return out

    def _read(self) -> dict:
        c, out = self.conf, {"available": bool(psutil), "reserve": self.reserve()}
        if not psutil:
            return out
        load, cores = self.cpu()
        out.update(cpus=psutil.cpu_count(), load=load, cores=cores, mem=round(psutil.virtual_memory().percent))
        roots = self._procs(c.get("worker_match", ""))
        out["worker"] = {"running": bool(roots), "procs": len(self._tree(roots)), "configured": bool(c.get("worker_start")),
                         "lab": c.get("worker_lab")}  # the lab this PC's farm worker serves (config `compute.worker_lab`)
        jobs = []
        for j in c.get("math_jobs") or []:
            d, ps = Path(j.get("dir", "")), self._procs(j.get("match", ""))
            last, cpu = [], []
            for name in j.get("logs") or []:
                f = d / name
                lines = [x for x in f.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()] if f.exists() else []
                if lines:
                    last.append(f"{name.rsplit('.', 1)[0]}: {lines[-1][:120]}")
                    m = re.search(r"cpu_h=([\d.]+)", lines[-1])
                    if m:
                        cpu.append(float(m.group(1)))
            jobs.append({"name": j.get("name"), "lab": j.get("lab", "math"), "running": bool(ps), "stopping": (d / "STOP").exists(),
                         "last": last, "can_start": bool(j.get("start")), "resumable": bool(j.get("resumable", False)),
                         "cpu_h": max(cpu) if cpu else None, "cap_cpu_hours": j.get("cap_cpu_hours"), "workers": len(cpu)})
        out["jobs"] = jobs
        return out

    def act(self, action: str, n=None, name: str | None = None) -> dict:
        c = self.conf
        if action == "reserve":
            cpus = (psutil.cpu_count() if psutil else 16) or 16
            self.db.set_state("math_reserve", max(0, min(int(n or 0), cpus - 2)))  # the farm always keeps two cores
            self.apply()
        elif action == "worker_start":
            if not c.get("worker_start"):
                raise ValueError("no farm-worker launcher configured (compute.worker_start)")
            if self._procs(c.get("worker_match", "")):
                raise ValueError("the farm worker is already running")
            subprocess.Popen(["explorer.exe", c["worker_start"]])
        elif action == "worker_stop":
            if not c.get("worker_stop"):
                raise ValueError("no farm-worker stop script configured (compute.worker_stop)")
            subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", c["worker_stop"]], capture_output=True, timeout=120)
        elif action in ("job_start", "job_stop"):
            j = next((x for x in c.get("math_jobs") or [] if x.get("name") == name), None)
            if not j:
                raise ValueError(f"no job `{name}` in the compute config")
            d = Path(j["dir"])
            if action == "job_stop":
                (d / "STOP").write_text("stopped from Spider Lab's compute desk\n", encoding="utf-8")
            else:
                if not j.get("start"):
                    raise ValueError(f"`{name}` has no launcher")
                if self._procs(j.get("match", "")):
                    raise ValueError(f"`{name}` is already running")
                (d / "STOP").unlink(missing_ok=True)
                subprocess.Popen(["explorer.exe", j["start"]])
        else:
            raise ValueError(f"unknown action `{action}`")
        time.sleep(1.5)
        return self.status()
