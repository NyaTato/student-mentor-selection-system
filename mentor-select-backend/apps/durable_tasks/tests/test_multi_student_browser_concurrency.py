"""Five isolated browser sessions exercise concurrent synthetic student flows."""

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from django.db.models import Count


def _port_is_free(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return False
    except OSError:
        return True


@pytest.mark.django_db(transaction=True)
def test_five_student_browser_sessions_create_teams_invite_and_submit_concurrently():
    from django.utils import timezone

    from apps.academic_year.models import AcademicYear
    from apps.common.enums import AcademicYearStatus, SystemStateValue, UserRole, UserStatus
    from apps.students.models import StudentProfile
    from apps.system.models import SystemState
    from apps.teams.models import (
        StudentTeam, TeamApplication, TeamApplicationMember, TeamMembership,
        TeamOperationLog,
    )
    from apps.teachers.models import Major, TeacherProfile, TeacherQuota
    from apps.users.models import User

    if not _port_is_free(3000) or not _port_is_free(8000):
        pytest.fail("candidate browser ports 3000/8000 are occupied; refusing unknown services")

    year = AcademicYear.objects.create(
        name="2098-2099", start_year=2098, end_year=2099,
        status=AcademicYearStatus.ACTIVE.value,
    )
    SystemState.objects.create(
        academic_year=year, current_state=SystemStateValue.FIRST_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    major = Major.objects.create(name="多会话合成专业", normalized_name="多会话合成专业")
    teacher_user = User.objects.create_user(
        username="multi_browser_teacher", password="SyntheticPass123!",
        role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
    )
    teacher = TeacherProfile.objects.create(
        user=teacher_user, teacher_number="SYNTH-MULTI-T-01", name="多会话合成导师",
        college="合成院系", title="讲师",
    )
    teacher.majors.add(major)
    TeacherQuota.objects.create(academic_year=year, teacher=teacher, max_quota=5)

    students = []
    for index in range(1, 6):
        user = User.objects.create_user(
            username=f"multi_browser_student_{index:02d}", password="SyntheticPass123!",
            role=UserRole.STUDENT.value, status=UserStatus.ACTIVE.value,
        )
        profile = StudentProfile.objects.create(
            user=user, student_number=f"SYNTH-MULTI-{index:02d}",
            name=f"多会话合成学生{index:02d}", major=major.name,
            class_name="多会话合成班",
        )
        students.append(profile)

    backend = Path(__file__).resolve().parents[3]
    project_root = Path(__file__).resolve().parents[5]
    frontend = project_root / "work" / "vnext-20261127-frontend"
    delivery = project_root / "work" / "vnext-delivery-20261127"
    browser_script = delivery / "browser_mysql_multi_student_concurrency.cjs"
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    backend_process = frontend_process = None
    try:
        backend_process = subprocess.Popen(
            [sys.executable, "manage.py", "runserver", "127.0.0.1:8000", "--noreload",
             "--verbosity", "0", "--settings=config.settings.test_mysql"],
            cwd=backend, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
        )
        frontend_process = subprocess.Popen(
            [shutil.which("node"), str(frontend / "node_modules" / "vite" / "bin" / "vite.js"),
             "--host", "127.0.0.1", "--port", "3000", "--strictPort"],
            cwd=frontend, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
        )
        for port in (8000, 3000):
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                proc = backend_process if port == 8000 else frontend_process
                if proc.poll() is not None:
                    pytest.fail(f"candidate server exited early on port {port}; exit={proc.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.25)
            else:
                pytest.fail(f"candidate server did not become ready on port {port}")

        result = subprocess.run(
            ["node", str(browser_script)], cwd=delivery, env=env,
            text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=180,
        )
        print(result.stdout)
        if result.stderr:
            print("--- browser stderr ---")
            print(result.stderr)
        assert result.returncode == 0, result.stdout + "\n" + result.stderr
    finally:
        for proc in (frontend_process, backend_process):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    teams = list(StudentTeam.objects.filter(academic_year=year))
    assert len(teams) == 3
    team_sizes = sorted(
        TeamMembership.objects.filter(team__in=teams)
        .values("team_id").annotate(member_count=Count("id"))
        .values_list("member_count", flat=True)
    )
    assert team_sizes == [1, 2, 2]
    assert TeamMembership.objects.filter(team__in=teams, student__in=students).count() == 5
    applications = list(TeamApplication.objects.filter(team__in=teams, academic_year=year))
    assert len(applications) == 3
    assert all(application.status == TeamApplication.Status.PENDING for application in applications)
    snapshots = TeamApplicationMember.objects.filter(team_application__in=applications)
    assert snapshots.count() == 5
    assert snapshots.values("student_id").distinct().count() == 5
    assert TeamOperationLog.objects.filter(
        team__in=teams, action="TEAM_APPLICATION_SUBMITTED",
    ).count() == 3
