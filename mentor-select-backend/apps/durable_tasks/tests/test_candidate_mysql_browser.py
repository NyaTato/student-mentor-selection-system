"""Small real-browser acceptance slice against isolated MySQL and synthetic accounts."""

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest


def _port_is_free(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return False
    except OSError:
        return True


@pytest.mark.django_db(transaction=True)
def test_student_teacher_admin_browser_slice_uses_isolated_mysql():
    from apps.academic_year.models import AcademicYear
    from apps.common.enums import AcademicYearStatus, SystemStateValue, UserRole, UserStatus
    from apps.students.models import StudentProfile
    from apps.system.models import SystemState
    from apps.teachers.models import Major, TeacherProfile, TeacherQuota
    from apps.users.models import AdminProfile, User
    from apps.teams.models import StudentTeam, TeamMembership

    if not _port_is_free(3000) or not _port_is_free(8000):
        pytest.fail("candidate browser ports 3000/8000 are occupied; refusing to reuse unknown services")

    year = AcademicYear.objects.create(
        name="2098-2099", start_year=2098, end_year=2099,
        status=AcademicYearStatus.ACTIVE.value,
    )
    SystemState.objects.create(
        academic_year=year, current_state=SystemStateValue.FIRST_ROUND_OPEN.value,
        state_changed_at=__import__("django.utils.timezone", fromlist=["now"]).now(),
    )
    admin = User.objects.create_user(
        username="browser_admin_synthetic", password="SyntheticPass123!",
        role=UserRole.ADMIN.value, status=UserStatus.ACTIVE.value,
    )
    AdminProfile.objects.create(user=admin, name="合成管理员")
    teacher = User.objects.create_user(
        username="browser_teacher_synthetic", password="SyntheticPass123!",
        role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
    )
    teacher_profile = TeacherProfile.objects.create(
        user=teacher, teacher_number="SYNTH-T-01", name="合成导师",
        college="合成学院", research_area="合成研究方向",
    )
    major = Major.objects.create(name="合成专业", normalized_name="合成专业")
    teacher_profile.majors.add(major)
    TeacherQuota.objects.create(academic_year=year, teacher=teacher_profile, max_quota=5)
    student = User.objects.create_user(
        username="browser_student_synthetic", password="SyntheticPass123!",
        role=UserRole.STUDENT.value, status=UserStatus.ACTIVE.value,
    )
    StudentProfile.objects.create(
        user=student, student_number="SYNTH-S-01", name="合成学生",
        major="合成专业", class_name="合成班级",
    )

    backend = Path(__file__).resolve().parents[3]
    project_root = Path(__file__).resolve().parents[5]
    frontend = project_root / "work" / "vnext-20261127-frontend"
    delivery = project_root / "work" / "vnext-delivery-20261127"
    browser_script = delivery / "browser_mysql_three_role_smoke.cjs"
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    backend_process = frontend_process = None
    try:
        backend_process = subprocess.Popen(
            [sys.executable, "manage.py", "runserver", "127.0.0.1:8000", "--noreload", "--verbosity", "0", "--settings=config.settings.test_mysql"],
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
                    pytest.fail(f"candidate local server exited early on port {port}; exit={proc.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        pass
                    break
                except OSError:
                    time.sleep(0.25)
            else:
                pytest.fail(f"candidate local server did not become ready on port {port}")
        node_process = subprocess.Popen(
            ["node", str(browser_script)], cwd=delivery, env=env,
            text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        try:
            browser_output, _ = node_process.communicate(timeout=120)
        except subprocess.TimeoutExpired as exc:
            node_process.kill()
            browser_output, _ = node_process.communicate(timeout=10)
            browser_output = browser_output or (exc.stdout or "")
            print(browser_output)
            pytest.fail("candidate browser script timed out after 120s; see stage output above")
        print(browser_output)
        assert node_process.returncode == 0, browser_output
    finally:
        for proc in (frontend_process, backend_process):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    team = StudentTeam.objects.get(academic_year=year, leader_id=student.pk)
    assert TeamMembership.objects.filter(team=team, student_id=student.pk).count() == 1
    team_application = team.applications.get()
    assert team_application.status == 1
    assert team_application.teacher_id == teacher_profile.pk
