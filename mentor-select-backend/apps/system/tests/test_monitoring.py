from datetime import datetime, timezone

import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)
from rest_framework_simplejwt.tokens import RefreshToken

from apps.common.enums import UserRole, UserStatus
from apps.system import monitoring
from apps.users.models import User


def _stored_refresh(user, auth_version=None):
    token = RefreshToken.for_user(user)
    if auth_version is not None:
        token["auth_version"] = auth_version
    OutstandingToken.objects.filter(jti=token["jti"]).update(token=str(token))
    return token


@pytest.mark.django_db
def test_monitoring_endpoint_is_admin_only(db):
    endpoint = "/api/v2/system/monitoring/"
    anonymous = APIClient().get(endpoint)
    assert anonymous.status_code == 401

    teacher = User.objects.create_user(
        username="monitor_teacher", password="test-password", role=UserRole.TEACHER
    )
    admin = User.objects.create_user(
        username="monitor_admin", password="test-password", role=UserRole.ADMIN
    )
    client = APIClient()
    client.force_authenticate(user=teacher)
    assert client.get(endpoint).status_code == 403

    client.force_authenticate(user=admin)
    response = client.get(endpoint)
    assert response.status_code == 200
    data = response.data["data"]
    assert data["refresh_interval_seconds"] == 30
    assert data["requests_per_minute"]["window_seconds"] == 60
    service_names = {item["name"] for item in data["services"]}
    assert {"MySQL", "Redis", "Nginx", "Supervisor", "Gunicorn"}.issubset(service_names)
    assert all(name.startswith("异步 Worker ") for name in service_names - {
        "MySQL", "Redis", "Nginx", "Supervisor", "Gunicorn",
    })
    assert data["supervisor_status"] in {"ok", "unavailable"}
    assert isinstance(data["web_workers"], list)
    assert isinstance(data["async_workers"], list)


def test_web_worker_inventory_is_dynamic_and_separate_from_async_workers(monkeypatch):
    supervisor = {
        "status": "ok",
        "source": "supervisorctl status",
        "programs": {"mentor-backend": {"program": "mentor-backend", "status": "running", "pid": 100}},
    }
    monkeypatch.setattr(monitoring, "_gunicorn_worker_pids", lambda master_pid: [201, 202, 203, 204, 205])
    monkeypatch.setattr(
        monitoring,
        "_process_resource_rows",
        lambda pids, label: [
            {"name": f"{label} {index:02d}", "pid": pid, "status": "running",
             "cpu_percent": 0.0, "memory_bytes": 10_000, "uptime_seconds": 60,
             "sampled_at": "sample-time", "source": "/proc"}
            for index, pid in enumerate(pids, start=1)
        ],
    )
    rows = monitoring.web_worker_status(supervisor)
    assert len(rows) == 5
    assert [row["name"] for row in rows] == [f"Web Worker {i:02d}" for i in range(1, 6)]
    assert [row["pid"] for row in rows] == [201, 202, 203, 204, 205]


def test_supervisor_snapshot_discovers_async_worker_count_from_status_output(monkeypatch):
    class Result:
        returncode = 0
        stdout = (
            "mentor-backend RUNNING pid 100, uptime 0:01:00\n"
            "mentor-durable-worker:mentor-durable-worker_01 RUNNING pid 301, uptime 0:01:00\n"
            "mentor-durable-worker:mentor-durable-worker_02 RUNNING pid 302, uptime 0:01:00\n"
            "mentor-durable-worker:mentor-durable-worker_03 RUNNING pid 303, uptime 0:01:00\n"
        )

    monkeypatch.setattr(monitoring.subprocess, "run", lambda *args, **kwargs: Result())
    result = monitoring._supervisor_snapshot()
    async_programs = [name for name in result["programs"] if name.startswith(monitoring.ASYNC_WORKER_PREFIX)]
    assert result["status"] == "ok"
    assert result["programs"]["mentor-backend"]["pid"] == 100
    assert len(async_programs) == 3


@pytest.mark.django_db
def test_async_worker_inventory_uses_supervisor_and_durable_task_history(db):
    from django.utils import timezone as django_timezone
    from apps.durable_tasks.models import DurableTask, DurableTaskAttempt

    now = django_timezone.now()
    running_task = DurableTask.objects.create(
        task_type="test.synthetic", status="RUNNING", idempotency_key="monitor-running-worker",
        worker_id="worker-301", heartbeat_at=now,
    )
    completed = DurableTask.objects.create(
        task_type="test.synthetic", status="SUCCESS", idempotency_key="monitor-complete-worker",
        worker_id="worker-302", finished_at=now,
    )
    DurableTaskAttempt.objects.create(
        task=completed, attempt_number=1, worker_id="worker-302", status="SUCCESS",
        started_at=now, finished_at=now,
    )
    supervisor = {
        "status": "ok", "source": "supervisorctl status",
        "programs": {
            "mentor-durable-worker:mentor-durable-worker_01": {
                "program": "mentor-durable-worker:mentor-durable-worker_01", "status": "running", "pid": 301,
                "source": "supervisorctl status",
            },
            "mentor-durable-worker:mentor-durable-worker_02": {
                "program": "mentor-durable-worker:mentor-durable-worker_02", "status": "running", "pid": 302,
                "source": "supervisorctl status",
            },
        },
    }
    rows = monitoring._async_worker_status(supervisor)
    assert [row["name"] for row in rows] == ["异步 Worker 01", "异步 Worker 02"]
    assert (rows[0]["pid"], rows[0]["current_task_id"], rows[0]["current_task_status"]) == (
        301, running_task.pk, "RUNNING",
    )
    assert rows[0]["last_heartbeat"] == now.isoformat()
    assert rows[1]["current_task_id"] is None
    assert rows[1]["current_task_status"] == "idle"
    assert rows[1]["last_result"] == {"task_id": completed.pk, "status": "SUCCESS", "finished_at": now.isoformat()}


def test_nginx_request_count_uses_rolling_window_and_real_log(monkeypatch, tmp_path):
    now = datetime(2026, 12, 2, 12, 0, 30, tzinfo=timezone.utc)
    log = tmp_path / "access.log"
    log.write_bytes(
        b'127.0.0.1 - - [02/Dec/2026:12:00:01 +0000] "GET /a HTTP/1.1" 200 10\n'
        b'127.0.0.1 - - [02/Dec/2026:11:59:29 +0000] "GET /old HTTP/1.1" 200 10\n'
        b'127.0.0.1 - - [02/Dec/2026:12:00:31 +0000] "GET /future HTTP/1.1" 200 10\n'
    )
    monkeypatch.setattr(monitoring, "NGINX_LOG_PATH", log)
    result = monitoring.nginx_request_count(now)
    assert result["status"] == "ok"
    assert result["value"] == 1
    assert result["window_seconds"] == 60


def test_nginx_counter_reports_unavailable_if_bounded_tail_cannot_cover_window(monkeypatch, tmp_path):
    now = datetime(2026, 12, 2, 12, 0, 30, tzinfo=timezone.utc)
    log = tmp_path / "access.log"
    log.write_bytes(
        b'127.0.0.1 - - [02/Dec/2026:12:00:10 +0000] "GET /new HTTP/1.1" 200 10\n'
        b'x' * 2048
    )
    monkeypatch.setattr(monitoring, "NGINX_LOG_PATH", log)
    monkeypatch.setattr(monitoring, "MAX_NGINX_LOG_BYTES", 128)
    result = monitoring.nginx_request_count(now)
    assert result["status"] == "unavailable"
    assert result["value"] is None


@pytest.mark.django_db
def test_active_users_count_only_live_non_revoked_sessions(db):
    admin = User.objects.create_user(
        username="monitor_session_admin", password="test-password", role=UserRole.ADMIN
    )
    teacher = User.objects.create_user(
        username="monitor_session_teacher", password="test-password", role=UserRole.TEACHER
    )
    _stored_refresh(admin, admin.auth_token_version)
    blacklisted = _stored_refresh(teacher, teacher.auth_token_version)
    outstanding = OutstandingToken.objects.get(jti=blacklisted["jti"])
    BlacklistedToken.objects.create(token=outstanding)

    revoked = User.objects.create_user(
        username="monitor_revoked", password="test-password", role=UserRole.STUDENT
    )
    _stored_refresh(revoked, revoked.auth_token_version)
    revoked.auth_token_version += 1
    revoked.save(update_fields=["auth_token_version"])

    inactive = User.objects.create_user(
        username="monitor_inactive", password="test-password", role=UserRole.STUDENT,
        status=UserStatus.DISABLED,
    )
    _stored_refresh(inactive, inactive.auth_token_version)

    result = monitoring.active_user_count()
    assert result["status"] == "ok"
    assert result["value"] == 1
    assert result["window_seconds"] == 7 * 24 * 60 * 60


@pytest.mark.django_db
def test_login_persists_auth_version_claim_to_outstanding_session(db):
    user = User.objects.create_user(
        username="monitor_login", password="monitor-login-password", role=UserRole.ADMIN
    )
    response = APIClient().post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": "monitor-login-password"},
        format="json",
    )
    assert response.status_code == 200
    refresh = RefreshToken(response.data["data"]["refresh"])
    stored = OutstandingToken.objects.get(jti=refresh["jti"])
    assert RefreshToken(stored.token)["auth_version"] == user.auth_token_version


@pytest.mark.django_db
def test_rotated_refresh_persists_the_current_signed_session(db):
    user = User.objects.create_user(
        username="monitor_rotate", password="monitor-login-password", role=UserRole.ADMIN
    )
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": "monitor-login-password"},
        format="json",
    )
    old_refresh = login.data["data"]["refresh"]
    rotated = client.post(
        "/api/v1/auth/refresh/", {"refresh": old_refresh}, format="json"
    )
    assert rotated.status_code == 200
    current = RefreshToken(rotated.data["data"]["refresh"])
    stored = OutstandingToken.objects.get(jti=current["jti"])
    assert RefreshToken(stored.token)["auth_version"] == user.auth_token_version
