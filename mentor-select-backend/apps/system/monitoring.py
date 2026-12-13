"""Lightweight, read-only monitoring from the host OS and configured services."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.conf import settings
from django.utils import timezone as django_timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from apps.common.enums import UserStatus
from apps.common.permissions import IsAdmin
from apps.common.response import ApiResponse
from apps.users.authentication import AUTH_VERSION_CLAIM

REQUEST_WINDOW_SECONDS = 60
MAX_NGINX_LOG_BYTES = 8 * 1024 * 1024
MAX_SESSION_ROWS = 5000
SAMPLE_INTERVAL_SECONDS = 30
PROCESS_CPU_SAMPLE_SECONDS = 0.1
NGINX_LOG_PATH = Path(os.environ.get("SYSTEM_MONITOR_NGINX_ACCESS_LOG", "/var/log/nginx/access.log"))
PROC_ROOT = Path("/proc")
NGINX_TIMESTAMP_RE = re.compile(rb"\[([^\]]+)\]")
GUNICORN_SUPERVISOR_PROGRAM = "mentor-backend"
ASYNC_WORKER_PREFIX = "mentor-durable-worker:"


def _linux_uptime() -> dict:
    try:
        raw = Path("/proc/uptime").read_text(encoding="ascii").split()[0]
        seconds = max(0, int(float(raw)))
        boot_time = datetime.now(timezone.utc) - timedelta(seconds=seconds)
        return {"value_seconds": seconds, "boot_time": boot_time.isoformat(), "status": "ok", "source": "/proc/uptime"}
    except (OSError, ValueError, IndexError):
        return {"value_seconds": None, "boot_time": None, "status": "unavailable", "source": "/proc/uptime"}


def _cpu_counters() -> tuple[int, int]:
    fields = Path("/proc/stat").read_text(encoding="ascii").splitlines()[0].split()[1:]
    values = [int(item) for item in fields]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return sum(values), idle


def _cpu_usage() -> dict:
    try:
        before = _cpu_counters()
        time.sleep(0.1)
        after = _cpu_counters()
        total, idle = after[0] - before[0], after[1] - before[1]
        if total <= 0:
            return {"value_percent": None, "status": "unavailable", "source": "/proc/stat"}
        value = round(max(0.0, min(100.0, (total - idle) * 100.0 / total)), 1)
        return {"value_percent": value, "status": "ok", "source": "/proc/stat (100ms sample)"}
    except (OSError, ValueError, IndexError):
        return {"value_percent": None, "status": "unavailable", "source": "/proc/stat"}


def _memory_usage() -> dict:
    try:
        values = {}
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            key, raw = line.split(":", 1)
            if key in {"MemTotal", "MemAvailable"}:
                values[key] = int(raw.strip().split()[0]) * 1024
        total, available = values["MemTotal"], values["MemAvailable"]
        if total <= 0 or available < 0:
            return {"value_percent": None, "used_bytes": None, "total_bytes": None, "status": "unavailable", "source": "/proc/meminfo"}
        used = total - available
        return {"value_percent": round(used * 100.0 / total, 1), "used_bytes": used, "total_bytes": total, "status": "ok", "source": "/proc/meminfo (MemAvailable)"}
    except (OSError, ValueError, KeyError):
        return {"value_percent": None, "used_bytes": None, "total_bytes": None, "status": "unavailable", "source": "/proc/meminfo"}


def _disk_usage() -> dict:
    try:
        usage = shutil.disk_usage(settings.BASE_DIR)
        value = round(usage.used * 100.0 / usage.total, 1) if usage.total else None
        if value is None:
            return {"value_percent": None, "used_bytes": None, "total_bytes": None, "status": "unavailable", "source": "Django application filesystem"}
        return {"value_percent": value, "used_bytes": usage.used, "total_bytes": usage.total, "status": "ok", "source": "Django application filesystem"}
    except OSError:
        return {"value_percent": None, "used_bytes": None, "total_bytes": None, "status": "unavailable", "source": "Django application filesystem"}


def _parse_nginx_timestamp(raw: bytes) -> datetime | None:
    try:
        return datetime.strptime(raw.decode("ascii"), "%d/%b/%Y:%H:%M:%S %z").astimezone(timezone.utc)
    except (UnicodeDecodeError, ValueError):
        return None


def nginx_request_count(now: datetime | None = None) -> dict:
    """Count logged HTTP requests in a complete rolling 60-second window.

    Read only the active and one rotated access log, capped at 8 MiB total.
    If the bounded tail cannot prove coverage of the whole window, report unavailable.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=REQUEST_WINDOW_SECONDS)
    paths = (NGINX_LOG_PATH, Path(str(NGINX_LOG_PATH) + ".1"))
    chunks: list[bytes] = []
    total_bytes = 0
    truncated = False
    for path in paths:
        try:
            size = path.stat().st_size
            remaining = MAX_NGINX_LOG_BYTES - total_bytes
            if remaining <= 0:
                truncated = True
                break
            with path.open("rb") as stream:
                if size > remaining:
                    stream.seek(size - remaining)
                    stream.readline()  # discard a potentially partial first line
                    data = stream.read()
                    truncated = True
                else:
                    data = stream.read()
            chunks.append(data)
            total_bytes += len(data)
        except FileNotFoundError:
            if path == NGINX_LOG_PATH:
                return {"value": None, "window_seconds": REQUEST_WINDOW_SECONDS, "status": "unavailable", "source": str(NGINX_LOG_PATH)}
        except OSError:
            return {"value": None, "window_seconds": REQUEST_WINDOW_SECONDS, "status": "unavailable", "source": str(NGINX_LOG_PATH)}

    timestamps: list[datetime] = []
    for chunk in chunks:
        for match in NGINX_TIMESTAMP_RE.finditer(chunk):
            parsed = _parse_nginx_timestamp(match.group(1))
            if parsed is not None:
                timestamps.append(parsed)
    if not timestamps:
        return {"value": None, "window_seconds": REQUEST_WINDOW_SECONDS, "status": "unavailable", "source": "Nginx access log: no parseable timestamps"}
    if truncated and min(timestamps) > cutoff:
        return {"value": None, "window_seconds": REQUEST_WINDOW_SECONDS, "status": "unavailable", "source": "Nginx access log: bounded sample does not cover full window"}
    count = sum(cutoff <= item <= now for item in timestamps)
    return {"value": count, "window_seconds": REQUEST_WINDOW_SECONDS, "status": "ok", "source": "Nginx access log (rolling 60 seconds)"}


def active_user_count(now=None) -> dict:
    """Count distinct users with live, non-revoked JWT refresh sessions.

    The activity window is the configured refresh-token lifetime; no identifiers are returned.
    """
    now = now or django_timezone.now()
    lifetime = settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"]
    threshold = now - lifetime
    user_ids: set[int] = set()
    tokens = (OutstandingToken.objects.filter(expires_at__gt=now, created_at__gte=threshold)
              .exclude(blacklistedtoken__isnull=False).select_related("user")
              .order_by("-created_at").iterator(chunk_size=200))
    inspected = 0
    for outstanding in tokens:
        inspected += 1
        if inspected > MAX_SESSION_ROWS:
            return {"value": None, "window_seconds": int(lifetime.total_seconds()), "window_label": f"最近{int(lifetime.total_seconds() // 86400)}天内有效会话", "status": "unavailable", "source": "JWT session database: safety scan limit exceeded"}
        user = outstanding.user
        if not user or not user.is_active or user.status != UserStatus.ACTIVE.value:
            continue
        try:
            token = RefreshToken(outstanding.token)
        except TokenError:
            continue
        if str(token.get("user_id", "")) != str(user.pk):
            continue
        token_version = token.get(AUTH_VERSION_CLAIM)
        # Legacy outstanding rows were saved before app-specific claims were added.
        # Version 1 means no account-wide revoke has happened; later versions are
        # ambiguous and are excluded until a fresh login persists the signed token.
        if token_version != user.auth_token_version and not (
            token_version is None and user.auth_token_version == 1
        ):
            continue
        user_ids.add(user.pk)
    return {"value": len(user_ids), "window_seconds": int(lifetime.total_seconds()), "window_label": f"最近{int(lifetime.total_seconds() // 86400)}天内有效会话", "status": "ok", "source": "SimpleJWT OutstandingToken - blacklist - auth_version"}


def _systemctl(unit: str) -> dict:
    try:
        result = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True, timeout=1.5, check=False)
        if result.returncode == 0 and result.stdout.strip() == "active":
            state = "running"
        elif result.stdout.strip() in {"inactive", "failed", "deactivating", "maintenance"}:
            state = "stopped"
        else:
            state = "unavailable"
        return {"name": unit, "status": state, "source": f"systemctl is-active {unit}"}
    except (OSError, subprocess.TimeoutExpired):
        return {"name": unit, "status": "unavailable", "source": f"systemctl is-active {unit}"}


def _supervisor_snapshot() -> dict:
    """Read the live Supervisor process inventory once, with a short timeout."""
    try:
        proc = subprocess.run(["sudo", "-n", "supervisorctl", "status"], capture_output=True, text=True, timeout=2.0, check=False)
        if proc.returncode != 0:
            raise RuntimeError("supervisorctl returned nonzero")
        rows: dict[str, dict] = {}
        for line in proc.stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) >= 2:
                state = parts[1]
                detail = parts[2] if len(parts) > 2 else ""
                pid_match = re.search(r"\bpid\s+(\d+)\b", detail)
                rows[parts[0]] = {
                    "program": parts[0],
                    "status": "running" if state == "RUNNING" else "stopped" if state in {"STOPPED", "FATAL", "EXITED"} else "unavailable",
                    "pid": int(pid_match.group(1)) if pid_match and state == "RUNNING" else None,
                    "source": "supervisorctl status",
                }
        return {"status": "ok", "programs": rows, "source": "supervisorctl status"}
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        return {"status": "unavailable", "programs": {}, "source": "supervisorctl status"}


def _parse_proc_stat(raw: str) -> dict:
    """Parse the stable kernel fields from /proc/<pid>/stat."""
    right_paren = raw.rfind(")")
    if right_paren < 0:
        raise ValueError("invalid proc stat")
    comm = raw[raw.find("(") + 1:right_paren]
    fields = raw[right_paren + 2:].split()  # starts at field 3 (state)
    return {
        "comm": comm,
        "state": fields[0],
        "ppid": int(fields[1]),
        "cpu_ticks": int(fields[11]) + int(fields[12]),
        "start_ticks": int(fields[19]),
    }


def _gunicorn_worker_pids(master_pid: int) -> list[int]:
    """Discover Gunicorn workers as live direct children of its Supervisor master."""
    workers = []
    try:
        for entry in PROC_ROOT.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                pid = int(entry.name)
                stat = _parse_proc_stat((entry / "stat").read_text(encoding="ascii"))
                if pid == master_pid or stat["ppid"] != master_pid:
                    continue
                command = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
                if stat["comm"].lower().startswith("gunicorn") or "gunicorn" in command.lower() and "config.wsgi:application" in command:
                    workers.append(pid)
            except (OSError, ValueError, IndexError):
                continue
    except OSError:
        return []
    return sorted(workers)


def _proc_memory_rss(pid: int) -> int | None:
    try:
        for line in (PROC_ROOT / str(pid) / "status").read_text(encoding="ascii").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _process_resource_rows(pids: list[int], label_prefix: str) -> list[dict]:
    """Sample only the discovered worker PIDs; no system-wide process library is needed."""
    if not pids:
        return []
    before = {}
    for pid in pids:
        try:
            before[pid] = _parse_proc_stat((PROC_ROOT / str(pid) / "stat").read_text(encoding="ascii"))["cpu_ticks"]
        except (OSError, ValueError, IndexError):
            continue
    sample_started = time.monotonic()
    time.sleep(PROCESS_CPU_SAMPLE_SECONDS)
    sample_elapsed = max(0.001, time.monotonic() - sample_started)
    try:
        ticks_per_second = os.sysconf("SC_CLK_TCK")
        uptime_seconds = float((PROC_ROOT / "uptime").read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError, AttributeError):
        ticks_per_second, uptime_seconds = 0, None

    rows = []
    sampled_at = django_timezone.now().isoformat()
    for index, pid in enumerate(pids, start=1):
        try:
            current = _parse_proc_stat((PROC_ROOT / str(pid) / "stat").read_text(encoding="ascii"))
            rss = _proc_memory_rss(pid)
            cpu_percent = None
            if ticks_per_second and pid in before:
                delta_ticks = max(0, current["cpu_ticks"] - before[pid])
                cpu_percent = round(min(100.0, delta_ticks * 100.0 / ticks_per_second / sample_elapsed), 1)
            process_uptime = None
            if ticks_per_second and uptime_seconds is not None:
                process_uptime = max(0, int(uptime_seconds - current["start_ticks"] / ticks_per_second))
            rows.append({
                "name": f"{label_prefix} {index:02d}",
                "pid": pid,
                "status": "running" if current["state"] not in {"Z", "X"} else "stopped",
                "cpu_percent": cpu_percent,
                "memory_bytes": rss,
                "uptime_seconds": process_uptime,
                "sampled_at": sampled_at,
                "source": "/proc process stat/status",
            })
        except (OSError, ValueError, IndexError):
            rows.append({
                "name": f"{label_prefix} {index:02d}", "pid": pid, "status": "unavailable",
                "cpu_percent": None, "memory_bytes": None, "uptime_seconds": None,
                "sampled_at": sampled_at, "source": "/proc process stat/status",
            })
    return rows


def web_worker_status(supervisor: dict | None = None) -> list[dict]:
    supervisor = supervisor or _supervisor_snapshot()
    master = supervisor["programs"].get(GUNICORN_SUPERVISOR_PROGRAM)
    if supervisor["status"] != "ok" or not master or master["status"] != "running" or not master["pid"]:
        return []
    return _process_resource_rows(_gunicorn_worker_pids(master["pid"]), "Web Worker")


def _async_worker_status(supervisor: dict | None = None) -> list[dict]:
    supervisor = supervisor or _supervisor_snapshot()
    programs = supervisor["programs"]
    workers = [item for name, item in sorted(programs.items()) if name.startswith(ASYNC_WORKER_PREFIX)]
    worker_ids = [f"worker-{item['pid']}" for item in workers if item.get("pid")]
    active_by_worker: dict[str, dict] = {}
    latest_by_worker: dict[str, dict] = {}
    try:
        from apps.durable_tasks.models import DurableTask, DurableTaskAttempt

        for task in DurableTask.objects.filter(status="RUNNING", worker_id__in=worker_ids).only("id", "worker_id", "status", "heartbeat_at"):
            active_by_worker[task.worker_id] = {"id": task.pk, "status": task.status, "heartbeat_at": task.heartbeat_at.isoformat() if task.heartbeat_at else None}
        for worker_id in worker_ids:
            attempt = (DurableTaskAttempt.objects.filter(worker_id=worker_id, finished_at__isnull=False)
                       .exclude(status="RUNNING").order_by("-finished_at").only("task_id", "status", "finished_at").first())
            if attempt:
                latest_by_worker[worker_id] = {"task_id": attempt.task_id, "status": attempt.status, "finished_at": attempt.finished_at.isoformat()}
    except Exception:  # noqa: BLE001 - unavailable must not masquerade as an idle worker
        active_by_worker = {}
        latest_by_worker = {}
        database_available = False
    else:
        database_available = True

    result = []
    for index, item in enumerate(workers, start=1):
        worker_id = f"worker-{item['pid']}" if item.get("pid") else ""
        current = active_by_worker.get(worker_id)
        result.append({
            "name": f"异步 Worker {index:02d}",
            "supervisor_name": item["program"],
            "pid": item.get("pid"),
            "status": item["status"],
            "current_task_id": current["id"] if current else None,
            "current_task_status": current["status"] if current else ("unavailable" if not database_available else "idle"),
            "last_heartbeat": current["heartbeat_at"] if current else None,
            "last_result": latest_by_worker.get(worker_id),
            "source": "Supervisor 与 MySQL DurableTask/Attempt",
        })
    return result


def service_statuses(supervisor: dict | None = None) -> list[dict]:
    supervisor = supervisor or _supervisor_snapshot()
    services = [_systemctl(unit) for unit in ("mysql", "redis-server", "nginx", "supervisor")]
    programs = supervisor["programs"]
    gunicorn = programs.get(GUNICORN_SUPERVISOR_PROGRAM)
    services.append({
        "name": "Gunicorn", "status": gunicorn["status"] if gunicorn else "unavailable",
        "source": supervisor["source"],
    })
    workers = [item for name, item in sorted(programs.items()) if name.startswith(ASYNC_WORKER_PREFIX)]
    services.extend({"name": f"异步 Worker {index:02d}", "status": item["status"], "source": item["source"]}
                    for index, item in enumerate(workers, start=1))
    labels = {"mysql": "MySQL", "redis-server": "Redis", "nginx": "Nginx", "supervisor": "Supervisor"}
    for item in services:
        item["name"] = labels.get(item["name"], item["name"])
    return services


def monitoring_snapshot() -> dict:
    uptime = _linux_uptime()
    cpu, memory, disk = _cpu_usage(), _memory_usage(), _disk_usage()
    try:
        users = active_user_count()
    except Exception:  # noqa: BLE001 - unavailable is explicit; never fabricate a normal value
        users = {"value": None, "window_seconds": int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()), "status": "unavailable", "source": "JWT session database"}
    requests = nginx_request_count()
    supervisor = _supervisor_snapshot()
    services = service_statuses(supervisor)
    web_workers = web_worker_status(supervisor)
    async_workers = _async_worker_status(supervisor)
    has_unavailable = any(metric.get("status") != "ok" for metric in (uptime, cpu, memory, disk, users, requests))
    service_issue = any(item["status"] != "running" for item in services)
    overall = "unavailable" if has_unavailable else "degraded" if service_issue else "healthy"
    return {
        "sampled_at": django_timezone.now().isoformat(),
        "refresh_interval_seconds": SAMPLE_INTERVAL_SECONDS,
        "overall_status": overall,
        "uptime": uptime,
        "active_users": users,
        "requests_per_minute": requests,
        "cpu": cpu,
        "memory": memory,
        "disk": disk,
        "services": services,
        "supervisor_status": supervisor["status"],
        "web_workers": web_workers,
        "async_workers": async_workers,
    }


class SystemMonitoringView(APIView):
    """Admin-only host monitoring; read-only and bounded-cost probes."""
    authentication_classes = APIView.authentication_classes
    permission_classes = [IsAuthenticated, IsAdmin]

    def get(self, request):
        return ApiResponse.success(
            data=monitoring_snapshot(),
            message="监控数据采样完成",
            headers={"Cache-Control": "no-store, private"},
        )
