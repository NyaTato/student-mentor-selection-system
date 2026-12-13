"""MySQL-backed browser workflow for team invitations, review and teacher batch edit."""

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
def test_team_invite_review_and_admin_batch_edit_in_candidate_mysql_browser():
    from django.utils import timezone

    from apps.academic_year.models import AcademicYear
    from apps.common.enums import AcademicYearStatus, SystemStateValue, UserRole, UserStatus
    from apps.students.models import StudentProfile
    from apps.system.models import SystemState
    from apps.teachers.models import Major, TeacherProfile, TeacherQuota, TeacherProfileBatchAudit
    from apps.users.models import AdminProfile, User
    from apps.teams.models import StudentTeam, TeamApplication, TeamInvitation, TeamMembership
    from apps.assignments.models import Admission

    if not _port_is_free(3000) or not _port_is_free(8000):
        pytest.fail("candidate browser ports 3000/8000 are occupied; refusing unknown services")

    year = AcademicYear.objects.create(
        name="2098-2099", start_year=2098, end_year=2099,
        status=AcademicYearStatus.ACTIVE.value,
    )
    state = SystemState.objects.create(
        academic_year=year, current_state=SystemStateValue.FIRST_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    admin = User.objects.create_user(
        username="business_browser_admin", password="SyntheticPass123!",
        role=UserRole.ADMIN.value, status=UserStatus.ACTIVE.value,
    )
    AdminProfile.objects.create(user=admin, name="合成管理员")
    teacher = User.objects.create_user(
        username="business_browser_teacher", password="SyntheticPass123!",
        role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
    )
    teacher_profile = TeacherProfile.objects.create(
        # The admin edit form mirrors the production teacher-number rule: letters
        # and digits only. Keep browser fixtures valid so the save reaches the API.
        user=teacher, teacher_number="SYNTHBIZT01", name="闭环合成导师",
        college="合成学院", research_area="合成方向", profile="初始简介",
    )
    unauthorized_teacher_user = User.objects.create_user(
        username="business_browser_other_teacher", password="SyntheticPass123!",
        role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
    )
    TeacherProfile.objects.create(
        user=unauthorized_teacher_user, teacher_number="SYNTHBIZT02", name="无权限合成导师",
        college="合成学院", research_area="无关方向",
    )
    major = Major.objects.create(name="闭环合成专业", normalized_name="闭环合成专业")
    teacher_profile.majors.add(major)
    TeacherQuota.objects.create(academic_year=year, teacher=teacher_profile, max_quota=2)

    students = []
    for index in range(1, 4):
        user = User.objects.create_user(
            username=f"business_browser_student_{index:02d}", password="SyntheticPass123!",
            role=UserRole.STUDENT.value, status=UserStatus.ACTIVE.value,
        )
        profile = StudentProfile.objects.create(
            user=user, student_number=f"SYNTH-BIZ-S-{index:02d}",
            name=f"闭环合成学生{index:02d}", major="闭环合成专业", class_name="闭环合成班",
        )
        students.append((user, profile))

    backend = Path(__file__).resolve().parents[3]
    project_root = Path(__file__).resolve().parents[5]
    frontend = project_root / "work" / "vnext-20261127-frontend"
    delivery = project_root / "work" / "vnext-delivery-20261127"
    browser_script = delivery / "browser_mysql_business_closure.cjs"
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
                    pytest.fail(f"candidate server exited on {port}; exit={proc.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.25)
            else:
                pytest.fail(f"candidate server not ready on {port}")

        def run_browser_phase(name):
            node = subprocess.Popen(
                ["node", str(browser_script), name], cwd=delivery, env=env,
                text=True, encoding="utf-8", errors="replace",
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            try:
                output, _ = node.communicate(timeout=180)
            except subprocess.TimeoutExpired as exc:
                node.kill()
                output, _ = node.communicate(timeout=10)
                print(output or exc.stdout or "")
                pytest.fail(f"candidate business browser phase {name} timed out after 180s")
            print(output)
            assert node.returncode == 0, output

        run_browser_phase("students")
        # This test specifically exercises manual teacher review. Seed the isolated
        # year into review phase directly; the separate transition/auto-admission
        # task tests cover the production transition service.
        SystemState.objects.filter(pk=state.pk).update(
            current_state=SystemStateValue.TEACHER_REVIEW.value,
            state_changed_at=timezone.now(),
        )
        run_browser_phase("review_admin")
    finally:
        for proc in (frontend_process, backend_process):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    state.refresh_from_db()
    assert state.current_state == SystemStateValue.TEACHER_REVIEW.value
    teams = list(StudentTeam.objects.filter(academic_year=year).order_by("leader_id"))
    assert len(teams) == 2
    assert TeamMembership.objects.filter(team=teams[0]).count() == 2
    assert TeamMembership.objects.filter(team=teams[1]).count() == 1
    assert TeamInvitation.objects.filter(team=teams[0], status=TeamInvitation.Status.ACCEPTED).count() == 1
    approved = TeamApplication.objects.get(team__leader=students[0][1])
    rejected = TeamApplication.objects.get(team__leader=students[2][1])
    assert approved.status == TeamApplication.Status.APPROVED
    assert rejected.status == TeamApplication.Status.REJECTED
    assert Admission.objects.filter(academic_year=year, teacher=teacher_profile).count() == 2
    assert Admission.objects.filter(academic_year=year, teacher=teacher_profile, student__in=[students[0][1], students[1][1]]).count() == 2
    audit = TeacherProfileBatchAudit.objects.get(actor=admin)
    assert audit.results[0]["status"] == "success"
    teacher_profile.refresh_from_db()
    assert teacher_profile.profile == "MySQL 浏览器闭环单项联系方式"


@pytest.mark.django_db(transaction=True)
def test_second_round_team_leader_apply_and_member_restriction_in_candidate_mysql_browser():
    """Real Edge/MySQL coverage for per-member round eligibility and leader-only apply."""
    from django.utils import timezone

    from apps.academic_year.models import AcademicYear
    from apps.applications.models import Application
    from apps.common.enums import (
        AcademicYearStatus, ApplicationRound, ApplicationStatus,
        SystemStateValue, UserRole, UserStatus,
    )
    from apps.students.models import StudentProfile
    from apps.system.models import SystemState
    from apps.teachers.models import Major, TeacherProfile, TeacherQuota
    from apps.teams.models import TeamApplication, TeamMembership
    from apps.teams.services import TeamService
    from apps.assignments.models import Admission
    from apps.users.models import User

    if not _port_is_free(3000) or not _port_is_free(8000):
        pytest.fail("candidate browser ports 3000/8000 are occupied; refusing unknown services")

    year = AcademicYear.objects.create(
        name="2093-2094", start_year=2093, end_year=2094,
        status=AcademicYearStatus.ACTIVE.value,
    )
    SystemState.objects.create(
        academic_year=year, current_state=SystemStateValue.SECOND_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    teacher_user = User.objects.create_user(
        username="second_round_browser_teacher", password="SyntheticPass123!",
        role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
    )
    teacher = TeacherProfile.objects.create(
        user=teacher_user, teacher_number="SYNTH-SECOND-T", name="第二轮合成导师",
        college="合成学院", research_area="合成方向",
    )
    major = Major.objects.create(name="第二轮合成专业", normalized_name="第二轮合成专业")
    teacher.majors.add(major)
    TeacherQuota.objects.create(academic_year=year, teacher=teacher, max_quota=3)

    students = []
    for index in (1, 2):
        user = User.objects.create_user(
            username=f"second_round_browser_student_{index:02d}", password="SyntheticPass123!",
            role=UserRole.STUDENT.value, status=UserStatus.ACTIVE.value,
        )
        profile = StudentProfile.objects.create(
            user=user, student_number=f"2093000{index}", name=f"第二轮合成学生{index}",
            major="第二轮合成专业", class_name="第二轮合成班",
        )
        students.append((user, profile))
        Application.objects.create(
            academic_year=year, student=profile, teacher=teacher,
            round=ApplicationRound.FIRST_ROUND.value,
            status=ApplicationStatus.REJECTED.value,
        )

    service = TeamService()
    team = service.create_team(students[0][0], year.pk)
    invitation = service.invite(students[0][0], team.pk, students[1][1].pk, team.version)
    team.refresh_from_db()
    service.respond_invitation(students[1][0], invitation.pk, invitation.version, team.version, True)
    team.refresh_from_db()
    assert TeamMembership.objects.filter(team=team).count() == 2

    backend = Path(__file__).resolve().parents[3]
    project_root = Path(__file__).resolve().parents[5]
    frontend = project_root / "work" / "vnext-20261127-frontend"
    delivery = project_root / "work" / "vnext-delivery-20261127"
    browser_script = delivery / "browser_mysql_business_closure.cjs"
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    processes = []
    try:
        for command, cwd in (
            ([sys.executable, "manage.py", "runserver", "127.0.0.1:8000", "--noreload", "--verbosity", "0", "--settings=config.settings.test_mysql"], backend),
            ([shutil.which("node"), str(frontend / "node_modules" / "vite" / "bin" / "vite.js"), "--host", "127.0.0.1", "--port", "3000", "--strictPort"], frontend),
        ):
            processes.append(subprocess.Popen(
                command, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
            ))
        for port, proc in ((8000, processes[0]), (3000, processes[1])):
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    pytest.fail(f"candidate process exited on port {port}; exit={proc.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.25)
            else:
                pytest.fail(f"candidate server not ready on port {port}")
        node = subprocess.run(
            ["node", str(browser_script), "second_round"], cwd=delivery, env=env,
            text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=180,
        )
        print(node.stdout)
        if node.stderr:
            print(node.stderr)
        assert node.returncode == 0, node.stdout + node.stderr
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    app = TeamApplication.objects.get(team=team, round=2)
    assert app.status == TeamApplication.Status.APPROVED
    assert Application.objects.filter(
        academic_year=year, student__in=[item[1] for item in students],
        round=ApplicationRound.SECOND_ROUND.value, status=ApplicationStatus.APPROVED.value,
    ).count() == 2
    assert Admission.objects.filter(academic_year=year, teacher=teacher).count() == 2


@pytest.mark.django_db(transaction=True)
def test_admin_excel_upload_worker_and_history_in_candidate_mysql_browser(tmp_path):
    """Real Edge upload + independent DB-polling Worker on synthetic MySQL data."""
    from io import BytesIO
    from openpyxl import load_workbook

    from django.core.files.storage import default_storage
    from django.utils import timezone

    from apps.academic_year.models import AcademicYear
    from apps.common.enums import AcademicYearStatus, SystemStateValue, UserRole, UserStatus
    from apps.durable_tasks.models import DurableTask
    from apps.imports.excel.constants import COMBINED_SHEET_COLUMNS
    from apps.imports.excel.template import ExcelTemplateGenerator
    from apps.imports.models import ImportLog, ImportTask
    from apps.students.models import StudentProfile
    from apps.system.models import SystemState
    from apps.teachers.models import Major, TeacherProfile, TeacherQuota
    from apps.teachers.services import TeacherProfileService
    from apps.users.models import AdminProfile, User

    if not _port_is_free(3000) or not _port_is_free(8000):
        pytest.fail("candidate browser ports 3000/8000 are occupied; refusing unknown services")

    year = AcademicYear.objects.create(
        name="2097-2098", start_year=2097, end_year=2098,
        status=AcademicYearStatus.ACTIVE.value,
    )
    SystemState.objects.create(
        academic_year=year, current_state=SystemStateValue.FIRST_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    admin = User.objects.create_user(
        username="async_import_admin", password="SyntheticPass123!",
        role=UserRole.ADMIN.value, status=UserStatus.ACTIVE.value,
    )
    AdminProfile.objects.create(user=admin, name="异步导入合成管理员")

    file_path = tmp_path / "synthetic_async_import.xlsx"
    workbook = load_workbook(BytesIO(ExcelTemplateGenerator.generate(4, mode="combined")))
    student_row = {
        "username": "20980001", "password": "", "name": "异步合成学生",
        "student_number": "20980001", "major": "异步测试专业", "class_name": "异步测试班",
        "department": "合成系", "phone": "13800000001", "email": "student@example.test",
    }
    teacher_row = {
        "username": "T20980001", "password": "SyntheticTeacherPass123!", "name": "异步合成导师",
        "teacher_number": "T20980001", "college": "合成学院", "title": "讲师",
        "research_area": "研究方向原文", "responsible_majors": "异步测试专业",
        "graduation_direction": "指导课题原文", "thesis_topic": "研究课题原文",
        "max_quota": "5", "student_requirement": "招生要求原文", "profile": "联系方式原文",
        "phone": "13900000001", "email": "teacher@example.test",
    }
    for sheet_name, values in (("学生", student_row), ("教师", teacher_row)):
        sheet = workbook[sheet_name]
        for column_index, (field, *_rest) in enumerate(COMBINED_SHEET_COLUMNS[sheet_name], 1):
            sheet.cell(row=4, column=column_index, value=values.get(field, ""))
    # A duplicate account in the second student row must be reported without
    # blocking the valid teacher and student rows in the same combined upload.
    student_sheet = workbook["学生"]
    for column_index, (field, *_rest) in enumerate(COMBINED_SHEET_COLUMNS["学生"], 1):
        student_sheet.cell(row=5, column=column_index, value=student_row.get(field, ""))
    Major.objects.create(name="异步测试专业", normalized_name=TeacherProfileService.normalize_major("异步测试专业"))
    workbook.save(file_path)

    backend = Path(__file__).resolve().parents[3]
    project_root = Path(__file__).resolve().parents[5]
    frontend = project_root / "work" / "vnext-20261127-frontend"
    delivery = project_root / "work" / "vnext-delivery-20261127"
    browser_script = delivery / "browser_mysql_async_import.cjs"
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    env["SYNTHETIC_IMPORT_FILE"] = str(file_path)
    browser_evidence_dir = delivery / "diagnostics" / f"excel_combined_browser_{time.strftime('%Y%m%d_%H%M%S')}"
    browser_evidence_dir.mkdir(parents=True, exist_ok=False)
    env["SYNTHETIC_IMPORT_SCREENSHOT"] = str(browser_evidence_dir / "result.png")
    processes = []
    try:
        for command, cwd, name in (
            ([sys.executable, "manage.py", "runserver", "127.0.0.1:8000", "--noreload", "--verbosity", "0", "--settings=config.settings.test_mysql"], backend, "candidate-django"),
            ([shutil.which("node"), str(frontend / "node_modules" / "vite" / "bin" / "vite.js"), "--host", "127.0.0.1", "--port", "3000", "--strictPort"], frontend, "candidate-vite"),
            ([sys.executable, "manage.py", "run_durable_worker", "--poll-interval=0.2", "--lease-seconds=30", "--worker-id=mysql-browser-import-worker", "--settings=config.settings.test_mysql"], backend, "isolated-mysql-worker"),
        ):
            processes.append(subprocess.Popen(
                command, cwd=cwd, env=env, stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
            ))
        for port, proc in ((8000, processes[0]), (3000, processes[1])):
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    pytest.fail(f"{name} candidate process exited; exit={proc.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.25)
            else:
                pytest.fail(f"candidate server not ready on {port}")

        node = subprocess.Popen(
            ["node", str(browser_script)], cwd=delivery, env=env,
            text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        try:
            output, _ = node.communicate(timeout=240)
        except subprocess.TimeoutExpired:
            node.kill()
            output, _ = node.communicate(timeout=10)
            pytest.fail(f"async import browser timed out; output={output}")
        print(output)
        assert node.returncode == 0, output
    finally:
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    imported_user = User.objects.get(username="20980001")
    imported_profile = StudentProfile.objects.get(user=imported_user)
    assert imported_profile.student_number == "20980001"
    task = ImportTask.objects.get(file_name="synthetic_async_import.xlsx")
    assert task.status == 3  # PARTIAL: two valid rows and one duplicate-account failure
    assert task.total_rows == 3
    assert task.success_count == 2
    assert task.failed_count == 1
    assert ImportLog.objects.filter(task=task).count() == 3
    assert ImportLog.objects.filter(task=task, status=1).count() == 2
    imported_student = User.objects.get(username="20980001")
    assert imported_student.check_password("Mentor@20980001")
    assert imported_student.password != "Mentor@20980001"
    imported_teacher = User.objects.get(username="T20980001")
    assert imported_teacher.check_password("SyntheticTeacherPass123!")
    assert imported_teacher.password != "SyntheticTeacherPass123!"
    teacher_profile = TeacherProfile.objects.get(user=imported_teacher)
    assert teacher_profile.majors.values_list("name", flat=True).get() == "异步测试专业"
    assert (teacher_profile.graduation_direction, teacher_profile.thesis_topic,
            teacher_profile.student_requirement, teacher_profile.profile,
            teacher_profile.phone, teacher_profile.email) == (
        "指导课题原文", "研究课题原文", "招生要求原文", "联系方式原文",
        "13900000001", "teacher@example.test",
    )
    assert TeacherQuota.objects.get(academic_year=year, teacher=teacher_profile).max_quota == 5
    row_logs = " ".join(ImportLog.objects.filter(task=task).values_list("row_data", flat=True))
    for private_value in ("SyntheticTeacherPass123!", "Mentor@20980001", "student@example.test",
                          "teacher@example.test", "13800000001", "13900000001"):
        assert private_value not in row_logs
    durable = DurableTask.objects.get(task_type="excel_import", payload__import_task_id=task.pk)
    assert durable.status == "SUCCESS"
    assert durable.attempts.count() == 1
    assert task.file_path and default_storage.exists(task.file_path)
    # The upload is confirmed to have survived through Worker execution; clean
    # only this synthetic file after verifying persistence.
    default_storage.delete(task.file_path)
    assert not default_storage.exists(task.file_path)


@pytest.mark.django_db(transaction=True)
def test_auto_assignment_task_executes_and_survives_browser_reload_in_candidate_mysql():
    """Real Edge + independent Worker: enqueue, execute, history and DB result."""
    from django.utils import timezone

    from apps.academic_year.models import AcademicYear
    from apps.assignments.models import Admission
    from apps.common.enums import AcademicYearStatus, SystemStateValue, UserRole, UserStatus
    from apps.durable_tasks.models import DurableTask, TaskState
    from apps.students.models import StudentProfile
    from apps.system.models import SystemState
    from apps.teachers.models import Major, TeacherProfile, TeacherQuota
    from apps.users.models import AdminProfile, User

    if not _port_is_free(3000) or not _port_is_free(8000):
        pytest.fail("candidate browser ports 3000/8000 are occupied; refusing unknown services")

    year = AcademicYear.objects.create(
        name="2096-2097", start_year=2096, end_year=2097,
        status=AcademicYearStatus.ACTIVE.value,
    )
    SystemState.objects.create(
        academic_year=year, current_state=SystemStateValue.AUTO_ASSIGN.value,
        state_changed_at=timezone.now(),
    )
    admin = User.objects.create_user(
        username="auto_browser_admin", password="SyntheticPass123!",
        role=UserRole.ADMIN.value, status=UserStatus.ACTIVE.value,
    )
    AdminProfile.objects.create(user=admin, name="自动分配合成管理员")
    teacher_user = User.objects.create_user(
        username="auto_browser_teacher", password="SyntheticPass123!",
        role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
    )
    teacher = TeacherProfile.objects.create(
        user=teacher_user, teacher_number="SYNTH-AUTO-T", name="自动分配合成导师",
        college="合成学院", research_area="合成研究方向",
    )
    major = Major.objects.create(name="自动分配合成专业", normalized_name="自动分配合成专业")
    teacher.majors.add(major)
    TeacherQuota.objects.create(academic_year=year, teacher=teacher, max_quota=2)
    student_user = User.objects.create_user(
        username="auto_browser_student", password="SyntheticPass123!",
        role=UserRole.STUDENT.value, status=UserStatus.ACTIVE.value,
    )
    StudentProfile.objects.create(
        user=student_user, student_number="20960001", name="自动分配合成学生",
        major="自动分配合成专业", class_name="自动分配合成班",
    )

    backend = Path(__file__).resolve().parents[3]
    project_root = Path(__file__).resolve().parents[5]
    frontend = project_root / "work" / "vnext-20261127-frontend"
    delivery = project_root / "work" / "vnext-delivery-20261127"
    browser_script = delivery / "browser_mysql_auto_assignment.cjs"
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    processes = []
    try:
        for command, cwd in (
            ([sys.executable, "manage.py", "runserver", "127.0.0.1:8000", "--noreload", "--verbosity", "0", "--settings=config.settings.test_mysql"], backend),
            ([shutil.which("node"), str(frontend / "node_modules" / "vite" / "bin" / "vite.js"), "--host", "127.0.0.1", "--port", "3000", "--strictPort"], frontend),
            ([sys.executable, "manage.py", "run_durable_worker", "--poll-interval=0.2", "--lease-seconds=30", "--worker-id=mysql-browser-auto-worker", "--settings=config.settings.test_mysql"], backend),
        ):
            processes.append(subprocess.Popen(
                command, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
            ))
        for port, proc in ((8000, processes[0]), (3000, processes[1])):
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    pytest.fail(f"candidate process exited on port {port}; exit={proc.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.25)
            else:
                pytest.fail(f"candidate server not ready on port {port}")
        node = subprocess.Popen(
            ["node", str(browser_script)], cwd=delivery, env=env,
            text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        try:
            output, _ = node.communicate(timeout=180)
        except subprocess.TimeoutExpired:
            node.kill()
            output, _ = node.communicate(timeout=10)
            pytest.fail(f"auto-assignment browser timed out; output={output}")
        print(output)
        assert node.returncode == 0, output
    finally:
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    task = DurableTask.objects.get(task_type="auto_assignment", payload__academic_year_id=year.pk)
    assert task.status == TaskState.SUCCESS
    assert task.attempts.count() == 1
    assert Admission.objects.filter(academic_year=year, student__student_number="20960001").count() == 1
    assert task.result["assigned_count"] == 1


@pytest.mark.django_db(transaction=True)
def test_first_round_transition_auto_admission_worker_history_in_candidate_mysql_browser():
    """Real admin phase transition enqueues; independent Worker records result."""
    from django.utils import timezone

    from apps.academic_year.models import AcademicYear
    from apps.applications.models import Application
    from apps.assignments.models import Admission
    from apps.common.enums import AcademicYearStatus, ApplicationRound, ApplicationStatus, SystemStateValue, UserRole, UserStatus
    from apps.durable_tasks.models import DurableTask, TaskState
    from apps.students.models import StudentProfile
    from apps.system.models import SystemState
    from apps.teachers.models import Major, TeacherProfile, TeacherQuota
    from apps.users.models import AdminProfile, User

    if not _port_is_free(3000) or not _port_is_free(8000):
        pytest.fail("candidate browser ports 3000/8000 are occupied; refusing unknown services")

    year = AcademicYear.objects.create(
        name="2095-2096", start_year=2095, end_year=2096,
        status=AcademicYearStatus.ACTIVE.value,
    )
    state = SystemState.objects.create(
        academic_year=year, current_state=SystemStateValue.FIRST_ROUND_OPEN.value,
        state_changed_at=timezone.now(),
    )
    admin = User.objects.create_user(
        username="first_round_browser_admin", password="SyntheticPass123!",
        role=UserRole.ADMIN.value, status=UserStatus.ACTIVE.value,
    )
    AdminProfile.objects.create(user=admin, name="自动录取合成管理员")
    teacher_user = User.objects.create_user(
        username="first_round_browser_teacher", password="SyntheticPass123!",
        role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
    )
    teacher = TeacherProfile.objects.create(
        user=teacher_user, teacher_number="SYNTH-FIRST-T", name="自动录取合成导师",
        college="合成学院", research_area="合成研究方向",
    )
    major = Major.objects.create(name="自动录取合成专业", normalized_name="自动录取合成专业")
    teacher.majors.add(major)
    TeacherQuota.objects.create(academic_year=year, teacher=teacher, max_quota=2)
    student_user = User.objects.create_user(
        username="first_round_browser_student", password="SyntheticPass123!",
        role=UserRole.STUDENT.value, status=UserStatus.ACTIVE.value,
    )
    student = StudentProfile.objects.create(
        user=student_user, student_number="20950001", name="自动录取合成学生",
        major="自动录取合成专业", class_name="自动录取合成班",
    )
    application = Application.objects.create(
        academic_year=year, student=student, teacher=teacher,
        round=ApplicationRound.FIRST_ROUND.value,
        status=ApplicationStatus.PENDING.value,
    )

    backend = Path(__file__).resolve().parents[3]
    project_root = Path(__file__).resolve().parents[5]
    frontend = project_root / "work" / "vnext-20261127-frontend"
    delivery = project_root / "work" / "vnext-delivery-20261127"
    browser_script = delivery / "browser_mysql_first_round_auto_admission.cjs"
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    processes = []
    try:
        for command, cwd in (
            ([sys.executable, "manage.py", "runserver", "127.0.0.1:8000", "--noreload", "--verbosity", "0", "--settings=config.settings.test_mysql"], backend),
            ([shutil.which("node"), str(frontend / "node_modules" / "vite" / "bin" / "vite.js"), "--host", "127.0.0.1", "--port", "3000", "--strictPort"], frontend),
            ([sys.executable, "manage.py", "run_durable_worker", "--poll-interval=0.2", "--lease-seconds=30", "--worker-id=mysql-browser-first-round-worker", "--settings=config.settings.test_mysql"], backend),
        ):
            processes.append(subprocess.Popen(
                command, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
            ))
        for port, proc in ((8000, processes[0]), (3000, processes[1])):
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    pytest.fail(f"candidate process exited on port {port}; exit={proc.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.25)
            else:
                pytest.fail(f"candidate server not ready on port {port}")
        node = subprocess.Popen(
            ["node", str(browser_script)], cwd=delivery, env=env,
            text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        try:
            output, _ = node.communicate(timeout=180)
        except subprocess.TimeoutExpired:
            node.kill()
            output, _ = node.communicate(timeout=10)
            pytest.fail(f"first-round auto-admission browser timed out; output={output}")
        print(output)
        assert node.returncode == 0, output
    finally:
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    task = DurableTask.objects.get(
        task_type="first_round_auto_admission", payload__academic_year_id=year.pk,
    )
    application.refresh_from_db()
    state.refresh_from_db()
    assert state.current_state == SystemStateValue.TEACHER_REVIEW.value
    assert task.status == TaskState.SUCCESS
    assert task.attempts.count() == 1
    assert task.result["auto_approved_count"] == 1
    assert application.status == ApplicationStatus.APPROVED.value
    assert application.auto_approved is True
    assert Admission.objects.filter(application=application).count() == 1


@pytest.mark.django_db(transaction=True)
def test_pending_cancel_and_manual_retry_in_real_mysql_admin_browser():
    """Cancel PENDING in Edge, retry FAILED in UI, execute retry in Worker."""
    from django.utils import timezone

    from apps.academic_year.models import AcademicYear
    from apps.assignments.models import Admission
    from apps.common.enums import AcademicYearStatus, SystemStateValue, UserRole, UserStatus
    from apps.durable_tasks.models import DurableTask, DurableTaskAttempt, TaskAttemptState, TaskState
    from apps.students.models import StudentProfile
    from apps.system.models import SystemState
    from apps.teachers.models import Major, TeacherProfile, TeacherQuota
    from apps.users.models import AdminProfile, User

    if not _port_is_free(3000) or not _port_is_free(8000):
        pytest.fail("candidate browser ports 3000/8000 are occupied; refusing unknown services")
    year = AcademicYear.objects.create(
        name="2094-2095", start_year=2094, end_year=2095,
        status=AcademicYearStatus.ACTIVE.value,
    )
    SystemState.objects.create(
        academic_year=year, current_state=SystemStateValue.AUTO_ASSIGN.value,
        state_changed_at=timezone.now(),
    )
    admin = User.objects.create_user(
        username="task_control_browser_admin", password="SyntheticPass123!",
        role=UserRole.ADMIN.value, status=UserStatus.ACTIVE.value,
    )
    AdminProfile.objects.create(user=admin, name="任务控制合成管理员")
    teacher_user = User.objects.create_user(
        username="task_control_browser_teacher", password="SyntheticPass123!",
        role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
    )
    teacher = TeacherProfile.objects.create(
        user=teacher_user, teacher_number="SYNTH-CONTROL-T", name="任务控制合成导师",
        college="合成学院", research_area="合成研究方向",
    )
    major = Major.objects.create(name="任务控制合成专业", normalized_name="任务控制合成专业")
    teacher.majors.add(major)
    TeacherQuota.objects.create(academic_year=year, teacher=teacher, max_quota=2)
    student_user = User.objects.create_user(
        username="task_control_browser_student", password="SyntheticPass123!",
        role=UserRole.STUDENT.value, status=UserStatus.ACTIVE.value,
    )
    StudentProfile.objects.create(
        user=student_user, student_number="20940001", name="任务重试合成学生",
        major="任务控制合成专业", class_name="任务控制合成班",
    )
    pending = DurableTask.objects.create(
        task_type="auto_assignment", status=TaskState.PENDING,
        idempotency_key=f"browser-cancel:{year.pk}",
        payload={"academic_year_id": year.pk, "triggered_by": admin.pk},
        requested_by=admin,
    )
    failed = DurableTask.objects.create(
        task_type="auto_assignment", status=TaskState.FAILED,
        idempotency_key=f"browser-retry:{year.pk}",
        payload={"academic_year_id": year.pk, "triggered_by": admin.pk},
        requested_by=admin, attempt_count=1, max_attempts=3,
        error_message="synthetic prior failure",
        started_at=timezone.now(), finished_at=timezone.now(),
    )
    DurableTaskAttempt.objects.create(
        task=failed, attempt_number=1, worker_id="synthetic-failed-worker",
        status=TaskAttemptState.FAILED, started_at=timezone.now(),
        finished_at=timezone.now(), error_message="synthetic prior failure",
    )

    backend = Path(__file__).resolve().parents[3]
    project_root = Path(__file__).resolve().parents[5]
    frontend = project_root / "work" / "vnext-20261127-frontend"
    delivery = project_root / "work" / "vnext-delivery-20261127"
    browser_script = delivery / "browser_mysql_task_cancel_retry.cjs"
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    env["SMSP_TEST_BACKEND_DIR"] = str(backend)
    env["SMSP_TEST_PYTHON_EXE"] = sys.executable
    env["SYNTHETIC_PENDING_TASK_ID"] = str(pending.pk)
    env["SYNTHETIC_FAILED_TASK_ID"] = str(failed.pk)
    processes = []
    try:
        for command, cwd in (
            ([sys.executable, "manage.py", "runserver", "127.0.0.1:8000", "--noreload", "--verbosity", "0", "--settings=config.settings.test_mysql"], backend),
            ([shutil.which("node"), str(frontend / "node_modules" / "vite" / "bin" / "vite.js"), "--host", "127.0.0.1", "--port", "3000", "--strictPort"], frontend),
        ):
            processes.append(subprocess.Popen(
                command, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
            ))
        for port, proc in ((8000, processes[0]), (3000, processes[1])):
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    pytest.fail(f"candidate process exited on port {port}; exit={proc.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.25)
            else:
                pytest.fail(f"candidate server not ready on port {port}")
        node = subprocess.Popen(
            ["node", str(browser_script)], cwd=delivery, env=env,
            text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        try:
            output, _ = node.communicate(timeout=180)
        except subprocess.TimeoutExpired:
            node.kill()
            output, _ = node.communicate(timeout=10)
            pytest.fail(f"task cancel/retry browser timed out; output={output}")
        print(output)
        assert node.returncode == 0, output
    finally:
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    pending.refresh_from_db()
    failed.refresh_from_db()
    retry = DurableTask.objects.get(retry_of=failed)
    assert pending.status == TaskState.CANCELLED
    assert pending.attempt_count == 0
    assert failed.status == TaskState.FAILED
    assert retry.status == TaskState.SUCCESS
    assert retry.attempt_count == 1
    assert retry.attempts.get().status == TaskAttemptState.SUCCESS
    assert Admission.objects.filter(academic_year=year, student__student_number="20940001").count() == 1
    assert retry.result["assigned_count"] == 1
