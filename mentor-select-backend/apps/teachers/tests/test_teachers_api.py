"""
导师模块 API 集成测试

覆盖端点：
TeacherProfileViewSet（/api/v1/teachers/profiles/）：
  - list / retrieve / create / update / delete / me / 过滤
TeacherQuotaViewSet（/api/v1/teachers/quotas/）：
  - list / retrieve / create / update / by-year / batch

注：test_teachers.py 已覆盖 model/service 与基本权限（list、me），
此处补充 API 层 CRUD 与名额端点。
"""
import pytest
from django.utils import timezone

from apps.academic_year.models import AcademicYear
from apps.applications.models import Application
from apps.applications.services import ApplicationService
from apps.assignments.models import Admission
from apps.common.enums import (
    AdmissionSource,
    AcademicYearStatus,
    ApplicationRound,
    ApplicationStatus,
    SystemStateValue,
    UserRole,
    UserStatus,
)
from apps.students.models import StudentProfile
from apps.system.models import SystemState
from apps.teachers.models import Major, TeacherProfile, TeacherQuota
from apps.teachers.models import TeacherProfileBatchAudit
from apps.users.models import User


def _make_teacher_user(username="newteacher", teacher_number="0002"):
    """创建一个无档案的导师用户"""
    return User.objects.create_user(
        username=username,
        password="TestPass123!",
        role=UserRole.TEACHER.value,
        status=UserStatus.ACTIVE.value,
    )


@pytest.mark.django_db
class TestTeacherProfileListRetrieveAPI:
    """导师档案 list / retrieve API 测试"""

    def test_admin_list_profiles(
        self, authenticated_client, teacher_profile
    ):
        """管理员查询导师档案列表"""
        resp = authenticated_client.get("/api/v1/teachers/profiles/")
        assert resp.status_code == 200
        items = resp.data["data"]
        if isinstance(items, dict):
            items = items.get("list", [])
        assert len(items) >= 1

    def test_student_can_list_profiles(self, student_client, teacher_profile):
        """学生可以查看导师列表（IsAdminOrReadOnly：只读允许）"""
        resp = student_client.get("/api/v1/teachers/profiles/")
        assert resp.status_code == 200

    def test_student_directory_filters_by_exact_responsible_major(
        self, student_client, student_profile, teacher_profile,
    ):
        """学生列表和详情接口只暴露明确负责其专业的导师。"""
        student_profile.major = "软件技术"
        student_profile.save(update_fields=["major"])
        software, _ = Major.objects.get_or_create(
            normalized_name="软件技术", defaults={"name": "软件技术"},
        )
        unrelated, _ = Major.objects.get_or_create(
            normalized_name="动漫制作技术", defaults={"name": "动漫制作技术"},
        )
        teacher_profile.majors.add(software)
        other_user = User.objects.create_user(
            username="unrelated_major_teacher", password="TestPass123!",
            role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
        )
        other_profile = TeacherProfile.objects.create(
            user=other_user, teacher_number="UNREL-MAJOR-01", name="无关专业导师",
            college="测试院系", title="讲师",
        )
        other_profile.majors.add(unrelated)

        response = student_client.get("/api/v1/teachers/profiles/")
        assert response.status_code == 200
        rows = response.data["data"]
        if isinstance(rows, dict):
            rows = rows.get("list", [])
        visible_ids = {row["user"] for row in rows}
        assert teacher_profile.user_id in visible_ids
        assert other_profile.user_id not in visible_ids
        assert student_client.get(
            f"/api/v1/teachers/profiles/{other_profile.user_id}/",
        ).status_code == 404

    def test_student_directory_filters_all_six_majors_and_shared_teacher(
        self, student_client, student_profile,
    ):
        """六个专业按正式多对多关系过滤，双专业导师同时出现在两类学生目录。"""
        major_names = [
            "大数据技术", "计算机网络技术", "软件技术",
            "人工智能技术应用", "动漫制作技术", "数字媒体技术",
        ]
        majors = {
            name: Major.objects.get_or_create(
                normalized_name=name, defaults={"name": name},
            )[0]
            for name in major_names
        }
        profiles = {}
        for index, name in enumerate(major_names, start=1):
            user = User.objects.create_user(
                username=f"major_filter_teacher_{index}", password="TestPass123!",
                role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
            )
            profile = TeacherProfile.objects.create(
                user=user, teacher_number=f"MF-00{index}", name=f"专业导师{index}",
                college="测试院系", title="讲师",
            )
            profile.majors.add(majors[name])
            profiles[name] = profile

        shared_user = User.objects.create_user(
            username="major_filter_shared_teacher", password="TestPass123!",
            role=UserRole.TEACHER.value, status=UserStatus.ACTIVE.value,
        )
        shared_profile = TeacherProfile.objects.create(
            user=shared_user, teacher_number="MF-SHARED", name="双专业导师",
            college="测试院系", title="讲师",
        )
        shared_profile.majors.add(
            majors["软件技术"], majors["人工智能技术应用"],
        )

        for name in major_names:
            student_profile.major = name
            student_profile.save(update_fields=["major"])
            response = student_client.get("/api/v1/teachers/profiles/")
            assert response.status_code == 200
            rows = response.data["data"]
            if isinstance(rows, dict):
                rows = rows.get("list", [])
            visible_ids = {row["user"] for row in rows}
            expected_ids = {profiles[name].user_id}
            if name in ("软件技术", "人工智能技术应用"):
                expected_ids.add(shared_profile.user_id)
            assert visible_ids == expected_ids, name

            unrelated = next(
                profile for other_name, profile in profiles.items()
                if other_name != name
            )
            assert student_client.get(
                f"/api/v1/teachers/profiles/{unrelated.user_id}/",
            ).status_code == 404, name

    def test_canonical_major_choices_include_digital_media(self, authenticated_client):
        response = authenticated_client.get("/api/v2/teachers/majors/")
        assert response.status_code == 200
        names = [item["name"] for item in response.data["data"]]
        assert {
            "大数据技术", "计算机网络技术", "软件技术", "人工智能技术应用",
            "动漫制作技术", "数字媒体技术",
        } == set(names)
        assert names.count("数字媒体技术") == 1

    def test_retrieve_profile(self, authenticated_client, teacher_profile):
        """查询单个导师档案（PK=user_id）"""
        resp = authenticated_client.get(
            f"/api/v1/teachers/profiles/{teacher_profile.user_id}/"
        )
        assert resp.status_code == 200
        assert resp.data["data"]["teacher_number"] == teacher_profile.teacher_number

    def test_retrieve_not_found(self, authenticated_client):
        """查询不存在的导师档案返回 404"""
        resp = authenticated_client.get("/api/v1/teachers/profiles/99999/")
        assert resp.status_code == 404

    def test_list_filter_by_college(
        self, authenticated_client, teacher_profile
    ):
        """按学院过滤"""
        resp = authenticated_client.get(
            "/api/v1/teachers/profiles/?college=计算机"
        )
        assert resp.status_code == 200
        items = resp.data["data"]
        if isinstance(items, dict):
            items = items.get("list", [])
        assert len(items) == 1

    def test_list_filter_by_keyword(
        self, authenticated_client, teacher_profile
    ):
        """按关键字（工号/姓名）过滤"""
        resp = authenticated_client.get(
            f"/api/v1/teachers/profiles/?keyword={teacher_profile.teacher_number}"
        )
        assert resp.status_code == 200
        items = resp.data["data"]
        if isinstance(items, dict):
            items = items.get("list", [])
        assert len(items) == 1

    def test_directory_counts_distinct_current_round_applicants(
        self, student_client, student_profile, teacher_profile, academic_year
    ):
        """Round and academic year scope applicant totals, separately from quotas."""
        from apps.users.models import User

        other_users = [
            User.objects.create_user(
                username=f"applicant_{index}",
                password="TestPass123!",
                role=UserRole.STUDENT.value,
                status=UserStatus.ACTIVE.value,
            )
            for index in (1, 2)
        ]
        other_profiles = [
            StudentProfile.objects.create(
                user=user,
                student_number=f"2025000{index}",
                name=f"申请学生{index}",
                major="计算机",
                class_name="软件一班",
            )
            for index, user in enumerate(other_users, start=1)
        ]
        prior_year = AcademicYear.objects.create(
            name="2023-2024",
            start_year=2023,
            end_year=2024,
            status=AcademicYearStatus.INACTIVE.value,
        )
        Application.objects.create(
            academic_year=prior_year,
            student=other_profiles[0],
            teacher=teacher_profile,
            round=ApplicationRound.FIRST_ROUND.value,
            status=ApplicationStatus.PENDING.value,
        )
        no_app_teacher_user = User.objects.create_user(
            username="directory_no_app_teacher",
            password="TestPass123!",
            role=UserRole.TEACHER.value,
            status=UserStatus.ACTIVE.value,
            is_active=True,
        )
        no_app_teacher = TeacherProfile.objects.create(
            user=no_app_teacher_user,
            teacher_number="DIRECTORY-NO-APP",
            name="无申请导师",
            college="计算机",
            title="讲师",
        )
        disabled_teacher_user = User.objects.create_user(
            username="directory_disabled_teacher",
            password="TestPass123!",
            role=UserRole.TEACHER.value,
            status=UserStatus.DISABLED.value,
            is_active=False,
        )
        TeacherProfile.objects.create(
            user=disabled_teacher_user,
            teacher_number="DIRECTORY-DISABLED",
            name="停用导师",
            college="计算机",
            title="讲师",
        )
        SystemState.objects.update_or_create(
            academic_year=academic_year,
            defaults={
                "current_state": SystemStateValue.TEACHER_REVIEW.value,
                "state_changed_at": timezone.now(),
            },
        )
        Application.objects.create(
            academic_year=academic_year,
            student=student_profile,
            teacher=teacher_profile,
            round=ApplicationRound.FIRST_ROUND.value,
            status=ApplicationStatus.REJECTED.value,
        )
        Application.objects.create(
            academic_year=academic_year,
            student=other_profiles[0],
            teacher=teacher_profile,
            round=ApplicationRound.FIRST_ROUND.value,
            status=ApplicationStatus.APPROVED.value,
        )
        Application.objects.create(
            academic_year=academic_year,
            student=other_profiles[1],
            teacher=teacher_profile,
            round=ApplicationRound.FIRST_ROUND.value,
            status=ApplicationStatus.CANCELLED.value,
        )
        Application.objects.create(
            academic_year=academic_year,
            student=other_profiles[1],
            teacher=teacher_profile,
            round=ApplicationRound.SECOND_ROUND.value,
            status=ApplicationStatus.PENDING.value,
        )

        response = student_client.get(
            f"/api/v2/teachers/profiles/directory/?academic_year={academic_year.id}"
        )
        assert response.status_code == 200
        teacher_data = next(
            row for row in response.data["data"]
            if row["teacher_id"] == teacher_profile.user_id
        )
        assert teacher_data["applicant_count"] == 2
        assert teacher_data["effective_applicant_count"] == 2
        assert teacher_data["pending_count"] == 0
        assert teacher_data["round_admitted_count"] == 1
        assert teacher_data["rejected_count"] == 1
        assert teacher_data["admitted_count"] == 0
        assert all(
            row["teacher_id"] != no_app_teacher.user_id
            for row in response.data["data"]
        )
        assert all(
            row["teacher_id"] != disabled_teacher_user.id
            for row in response.data["data"]
        )

        SystemState.objects.filter(academic_year=academic_year).update(
            current_state=SystemStateValue.SECOND_ROUND_OPEN.value
        )
        response = student_client.get(
            f"/api/v2/teachers/profiles/directory/?academic_year={academic_year.id}"
        )
        teacher_data = next(
            row for row in response.data["data"]
            if row["teacher_id"] == teacher_profile.user_id
        )
        assert teacher_data["applicant_count"] == 1
        assert teacher_data["pending_count"] == 1
        assert teacher_data["round_admitted_count"] == 0
        assert teacher_data["rejected_count"] == 0

        second_round_application = Application.objects.get(
            academic_year=academic_year,
            student=other_profiles[1],
            teacher=teacher_profile,
            round=ApplicationRound.SECOND_ROUND.value,
        )
        ApplicationService().cancel_second_round(
            second_round_application.id, other_users[1],
            expected_version=second_round_application.version,
        )
        response = student_client.get(
            f"/api/v2/teachers/profiles/directory/?academic_year={academic_year.id}"
        )
        teacher_data = next(
            row for row in response.data["data"]
            if row["teacher_id"] == teacher_profile.user_id
        )
        assert teacher_data["applicant_count"] == 0

        Application.objects.create(
            academic_year=academic_year,
            student=other_profiles[1],
            teacher=teacher_profile,
            round=ApplicationRound.SECOND_ROUND.value,
            status=ApplicationStatus.PENDING.value,
        )
        response = student_client.get(
            f"/api/v2/teachers/profiles/directory/?academic_year={academic_year.id}"
        )
        teacher_data = next(
            row for row in response.data["data"]
            if row["teacher_id"] == teacher_profile.user_id
        )
        assert teacher_data["applicant_count"] == 1

    def test_list_unauthenticated(self, api_client):
        """未认证用户不能查看导师列表"""
        resp = api_client.get("/api/v1/teachers/profiles/")
        assert resp.status_code == 401


@pytest.mark.django_db
class TestTeacherProfileCreateAPI:
    """导师档案 create API 测试"""

    def test_admin_create_profile_success(self, authenticated_client):
        """管理员创建导师档案成功"""
        user = _make_teacher_user()
        resp = authenticated_client.post(
            "/api/v1/teachers/profiles/",
            {
                "user": user.id,
                "teacher_number": "0002",
                "name": "新导师",
                "college": "计算机学院",
                "research_area": "机器学习",
            },
            format="json",
        )
        assert resp.status_code == 201
        data = resp.data["data"]
        assert data["teacher_number"] == "0002"
        assert data["name"] == "新导师"

    def test_student_cannot_create_profile(self, student_client):
        """学生不能创建导师档案（IsAdminOrReadOnly -> 403）"""
        user = _make_teacher_user()
        resp = student_client.post(
            "/api/v1/teachers/profiles/",
            {
                "user": user.id,
                "teacher_number": "0003",
                "name": "新导师",
                "college": "计算机学院",
            },
            format="json",
        )
        assert resp.status_code == 403

    def test_teacher_cannot_create_profile(self, teacher_client):
        """导师不能创建导师档案（IsAdminOrReadOnly -> 403）"""
        user = _make_teacher_user()
        resp = teacher_client.post(
            "/api/v1/teachers/profiles/",
            {
                "user": user.id,
                "teacher_number": "0004",
                "name": "新导师",
                "college": "计算机学院",
            },
            format="json",
        )
        assert resp.status_code == 403

    def test_create_duplicate_teacher_number(
        self, authenticated_client, teacher_profile
    ):
        """重复工号创建失败"""
        user = _make_teacher_user()
        resp = authenticated_client.post(
            "/api/v1/teachers/profiles/",
            {
                "user": user.id,
                "teacher_number": teacher_profile.teacher_number,
                "name": "新导师",
                "college": "计算机学院",
            },
            format="json",
        )
        assert resp.status_code == 400

    def test_create_invalid_teacher_number(
        self, authenticated_client
    ):
        """非法工号格式（含字母）返回 400"""
        user = _make_teacher_user()
        resp = authenticated_client.post(
            "/api/v1/teachers/profiles/",
            {
                "user": user.id,
                "teacher_number": "ABCD",  # 非 4-10 位数字
                "name": "新导师",
                "college": "计算机学院",
            },
            format="json",
        )
        assert resp.status_code == 400

    def test_create_invalid_name(self, authenticated_client):
        """非法姓名（单字符）返回 400"""
        user = _make_teacher_user()
        resp = authenticated_client.post(
            "/api/v1/teachers/profiles/",
            {
                "user": user.id,
                "teacher_number": "0005",
                "name": "A",  # 少于 2 字符
                "college": "计算机学院",
            },
            format="json",
        )
        assert resp.status_code == 400

    def test_create_missing_required_field(self, authenticated_client):
        """缺少必填字段返回 400"""
        user = _make_teacher_user()
        resp = authenticated_client.post(
            "/api/v1/teachers/profiles/",
            {
                "user": user.id,
                "teacher_number": "0006",
                "name": "新导师",
                # 缺少 college
            },
            format="json",
        )
        assert resp.status_code == 400


@pytest.mark.django_db
class TestTeacherProfileUpdateAPI:
    """导师档案 update API 测试"""

    def test_admin_update_profile(self, authenticated_client, teacher_profile):
        """管理员更新导师档案"""
        resp = authenticated_client.patch(
            f"/api/v1/teachers/profiles/{teacher_profile.user_id}/",
            {"college": "软件学院", "title": "教授"},
            format="json",
        )
        assert resp.status_code == 200
        assert resp.data["data"]["college"] == "软件学院"
        assert resp.data["data"]["title"] == "教授"

    def test_contact_alias_updates_profile_without_renaming_database_field(
        self, authenticated_client, teacher_profile,
    ):
        response = authenticated_client.patch(
            f"/api/v1/teachers/profiles/{teacher_profile.user_id}/",
            {"contact": "office@example.edu；020-12345678"},
            format="json",
        )
        assert response.status_code == 200
        teacher_profile.refresh_from_db()
        assert teacher_profile.profile == "office@example.edu；020-12345678"
        assert response.data["data"]["contact"] == teacher_profile.profile
        assert response.data["data"]["profile"] == teacher_profile.profile

    def test_student_cannot_update(self, student_client, teacher_profile):
        """学生不能更新导师档案（403）"""
        resp = student_client.patch(
            f"/api/v1/teachers/profiles/{teacher_profile.user_id}/",
            {"college": "软件学院"},
            format="json",
        )
        assert resp.status_code == 403

    def test_teacher_update_own_profile(self, teacher_client, teacher_profile):
        """导师 can update own profile and responsible-major relation."""
        response = teacher_client.put(
            f"/api/v2/teachers/{teacher_profile.user_id}/update",
            {"responsible_majors": ["计算机科学", "软件工程"]},
            format="json",
        )
        assert response.status_code == 200
        assert set(teacher_profile.majors.values_list("name", flat=True)) == {"计算机科学", "软件工程"}
        resp = teacher_client.patch(
            f"/api/v1/teachers/profiles/{teacher_profile.user_id}/",
            {"college": "软件学院"},
            format="json",
        )
        assert resp.status_code == 403

    def test_update_not_found(self, authenticated_client):
        """更新不存在的导师档案返回 404"""
        resp = authenticated_client.patch(
            "/api/v1/teachers/profiles/99999/",
            {"college": "软件学院"},
            format="json",
        )
        assert resp.status_code == 404

    def test_admin_batch_update_previews_and_isolates_quota_failures(
        self, authenticated_client, admin_user, teacher_profile, student_profile, academic_year,
    ):
        TeacherQuota.objects.create(
            academic_year=academic_year, teacher=teacher_profile, max_quota=2,
        )
        Admission.objects.create(
            academic_year=academic_year, student=student_profile,
            teacher=teacher_profile, source=AdmissionSource.ADMIT_ROUND1.value,
        )
        second_user = _make_teacher_user("batchteacher2", "BATCH-2")
        second = TeacherProfile.objects.create(
            user=second_user, teacher_number="BATCH-2", name="批量导师二",
            college=teacher_profile.college,
        )
        payload = {
            "teacher_ids": [teacher_profile.user_id, second.user_id],
            "academic_year": academic_year.pk,
            "filters": {"college": teacher_profile.college},
            "changes": {"profile": "批量更新简介", "max_quota": 0},
        }
        preview = authenticated_client.post(
            "/api/v2/teachers/profiles/batch-update-preview/", payload, format="json",
        )
        assert preview.status_code == 200
        assert preview.data["data"]["ready_count"] == 2
        assert preview.data["data"]["excluded_count"] == 0

        response = authenticated_client.post(
            "/api/v2/teachers/profiles/batch-update/",
            {**payload, "confirm": True}, format="json",
        )
        assert response.status_code == 200
        assert response.data["data"]["success_count"] == 1
        assert response.data["data"]["failure_count"] == 1
        teacher_profile.refresh_from_db()
        second.refresh_from_db()
        assert teacher_profile.profile != "批量更新简介"
        assert second.profile == "批量更新简介"
        assert TeacherQuota.objects.get(
            academic_year=academic_year, teacher=second,
        ).max_quota == 0
        audit = TeacherProfileBatchAudit.objects.get(pk=response.data["data"]["audit_id"])
        assert audit.actor_id == admin_user.pk
        assert len(audit.results) == 2
        assert all(row["status"] in {"success", "failed"} for row in audit.results)


@pytest.mark.django_db
class TestTeacherProfileDeleteAPI:
    """导师档案 delete API 测试"""

    def test_admin_delete_profile(self, authenticated_client, teacher_user):
        """管理员物理删除无业务引用的导师档案"""
        TeacherProfile.objects.create(
            user=teacher_user,
            teacher_number="0007",
            name="待删除",
            college="计算机学院",
        ) if False else None
        # 直接复用已有 teacher_profile
        # 为避免影响其它测试，单独创建一个
        user = _make_teacher_user("deltmp", "0008")
        TeacherProfile.objects.create(
            user=user, teacher_number="0008", name="待删", college="CS"
        )
        resp = authenticated_client.delete(f"/api/v1/teachers/profiles/{user.id}/")
        assert resp.status_code == 200
        assert not TeacherProfile.all_objects.filter(user_id=user.id).exists()

    def test_student_cannot_delete(self, student_client, teacher_profile):
        """学生不能删除导师档案（403）"""
        resp = student_client.delete(
            f"/api/v1/teachers/profiles/{teacher_profile.user_id}/"
        )
        assert resp.status_code == 403

    def test_delete_not_found(self, authenticated_client):
        """删除不存在的导师档案返回 404"""
        resp = authenticated_client.delete(
            "/api/v1/teachers/profiles/99999/"
        )
        assert resp.status_code == 404


@pytest.mark.django_db
class TestTeacherProfileMeAPI:
    """导师 me 端点 API 测试"""

    def test_teacher_me_success(self, teacher_client, teacher_profile):
        """导师查看自己的档案"""
        resp = teacher_client.get("/api/v1/teachers/profiles/me/")
        assert resp.status_code == 200
        assert resp.data["data"]["teacher_number"] == teacher_profile.teacher_number

    def test_student_cannot_access_me(self, student_client):
        """学生不能访问导师 me 端点（403）"""
        resp = student_client.get("/api/v1/teachers/profiles/me/")
        assert resp.status_code == 403

    def test_admin_cannot_access_teacher_me(self, authenticated_client):
        """管理员非导师角色，访问 me 端点被 IsTeacher 拦截（403）"""
        resp = authenticated_client.get("/api/v1/teachers/profiles/me/")
        assert resp.status_code == 403

    def test_me_unauthenticated(self, api_client):
        """未认证访问 me 返回 401"""
        resp = api_client.get("/api/v1/teachers/profiles/me/")
        assert resp.status_code == 401


@pytest.mark.django_db
class TestTeacherQuotaListRetrieveAPI:
    """导师名额 list / retrieve API 测试"""

    def test_admin_list_quotas(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """管理员查询名额列表"""
        TeacherQuota.objects.create(
            academic_year=academic_year,
            teacher=teacher_profile,
            max_quota=5,
        )
        resp = authenticated_client.get("/api/v1/teachers/quotas/")
        assert resp.status_code == 200
        items = resp.data["data"]
        if isinstance(items, dict):
            items = items.get("list", [])
        assert len(items) == 1

    def test_student_can_read_quotas_but_cannot_write(
        self, student_client, teacher_profile, academic_year
    ):
        """名额读契约：已认证用户可读汇总名额。

        学生选导师必须能看到剩余名额，因此 list/retrieve/by_year 对已认证开放；
        写操作（create/update/destroy/batch）仍为管理员专属（403）。
        """
        TeacherQuota.objects.create(
            academic_year=academic_year, teacher=teacher_profile, max_quota=5
        )
        resp = student_client.get("/api/v1/teachers/quotas/")
        assert resp.status_code == 200
        items = resp.data["data"]
        if isinstance(items, dict):
            items = items.get("list", [])
        assert len(items) == 1
        for field in ("id", "academic_year", "teacher", "max_quota"):
            assert field in items[0]

        resp = student_client.post(
            "/api/v1/teachers/quotas/",
            {"academic_year": academic_year.id, "teacher": teacher_profile.user_id, "max_quota": 9},
            format="json",
        )
        assert resp.status_code == 403

    def test_teacher_can_read_quotas_but_cannot_write(
        self, teacher_client, teacher_profile, academic_year
    ):
        """导师同样只能读名额，不能写（写操作 IsAdmin）。"""
        TeacherQuota.objects.create(
            academic_year=academic_year, teacher=teacher_profile, max_quota=5
        )
        resp = teacher_client.get("/api/v1/teachers/quotas/")
        assert resp.status_code == 200
        items = resp.data["data"]
        if isinstance(items, dict):
            items = items.get("list", [])
        assert len(items) == 1

        resp = teacher_client.post(
            "/api/v1/teachers/quotas/",
            {"academic_year": academic_year.id, "teacher": teacher_profile.user_id, "max_quota": 9},
            format="json",
        )
        assert resp.status_code == 403

    def test_retrieve_quota(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """查询单个名额"""
        quota = TeacherQuota.objects.create(
            academic_year=academic_year,
            teacher=teacher_profile,
            max_quota=5,
        )
        resp = authenticated_client.get(f"/api/v1/teachers/quotas/{quota.id}/")
        assert resp.status_code == 200
        assert resp.data["data"]["max_quota"] == 5

    def test_retrieve_quota_not_found(self, authenticated_client):
        """查询不存在的名额返回 404"""
        resp = authenticated_client.get("/api/v1/teachers/quotas/99999/")
        assert resp.status_code == 404

    def test_list_filter_by_academic_year(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """按学年过滤"""
        TeacherQuota.objects.create(
            academic_year=academic_year,
            teacher=teacher_profile,
            max_quota=5,
        )
        resp = authenticated_client.get(
            f"/api/v1/teachers/quotas/?academic_year={academic_year.id}"
        )
        assert resp.status_code == 200
        items = resp.data["data"]
        if isinstance(items, dict):
            items = items.get("list", [])
        assert len(items) == 1

    def test_list_unauthenticated(self, api_client):
        """未认证访问名额列表返回 401"""
        resp = api_client.get("/api/v1/teachers/quotas/")
        assert resp.status_code == 401


@pytest.mark.django_db
class TestTeacherQuotaCreateAPI:
    """导师名额 create API 测试"""

    def test_admin_create_quota_success(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """管理员创建名额成功"""
        resp = authenticated_client.post(
            "/api/v1/teachers/quotas/",
            {
                "academic_year": academic_year.id,
                "teacher": teacher_profile.user_id,
                "max_quota": 8,
            },
            format="json",
        )
        assert resp.status_code == 201
        assert resp.data["data"]["max_quota"] == 8

    def test_student_cannot_create_quota(self, student_client, academic_year, teacher_profile):
        """学生不能创建名额（403）"""
        resp = student_client.post(
            "/api/v1/teachers/quotas/",
            {
                "academic_year": academic_year.id,
                "teacher": teacher_profile.user_id,
                "max_quota": 8,
            },
            format="json",
        )
        assert resp.status_code == 403

    def test_create_duplicate_quota(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """重复创建（同年同导师）失败"""
        TeacherQuota.objects.create(
            academic_year=academic_year,
            teacher=teacher_profile,
            max_quota=3,
        )
        resp = authenticated_client.post(
            "/api/v1/teachers/quotas/",
            {
                "academic_year": academic_year.id,
                "teacher": teacher_profile.user_id,
                "max_quota": 5,
            },
            format="json",
        )
        assert resp.status_code == 400

    def test_create_invalid_quota_value(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """名额超限（>99）返回 400"""
        resp = authenticated_client.post(
            "/api/v1/teachers/quotas/",
            {
                "academic_year": academic_year.id,
                "teacher": teacher_profile.user_id,
                "max_quota": 200,
            },
            format="json",
        )
        assert resp.status_code == 400

    def test_create_negative_quota(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """负数名额返回 400"""
        resp = authenticated_client.post(
            "/api/v1/teachers/quotas/",
            {
                "academic_year": academic_year.id,
                "teacher": teacher_profile.user_id,
                "max_quota": -1,
            },
            format="json",
        )
        assert resp.status_code == 400


@pytest.mark.django_db
class TestTeacherQuotaUpdateAPI:
    """导师名额 update API 测试"""

    def test_admin_update_quota(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """管理员更新名额"""
        quota = TeacherQuota.objects.create(
            academic_year=academic_year,
            teacher=teacher_profile,
            max_quota=3,
        )
        resp = authenticated_client.patch(
            f"/api/v1/teachers/quotas/{quota.id}/",
            {"max_quota": 10},
            format="json",
        )
        assert resp.status_code == 200
        assert resp.data["data"]["max_quota"] == 10

    def test_student_cannot_update_quota(
        self, student_client, teacher_profile, academic_year
    ):
        """学生不能更新名额（403）"""
        quota = TeacherQuota.objects.create(
            academic_year=academic_year,
            teacher=teacher_profile,
            max_quota=3,
        )
        resp = student_client.patch(
            f"/api/v1/teachers/quotas/{quota.id}/",
            {"max_quota": 10},
            format="json",
        )
        assert resp.status_code == 403

    def test_update_quota_not_found(self, authenticated_client):
        """更新不存在的名额返回 404"""
        resp = authenticated_client.patch(
            "/api/v1/teachers/quotas/99999/",
            {"max_quota": 10},
            format="json",
        )
        assert resp.status_code == 404


@pytest.mark.django_db
class TestTeacherQuotaByYearAPI:
    """按学年查询名额 API 测试"""

    def test_by_year_success(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """按学年查询所有名额"""
        TeacherQuota.objects.create(
            academic_year=academic_year,
            teacher=teacher_profile,
            max_quota=5,
        )
        resp = authenticated_client.get(
            f"/api/v1/teachers/quotas/by-year/{academic_year.id}/"
        )
        assert resp.status_code == 200
        assert len(resp.data["data"]) == 1

    def test_by_year_empty(self, authenticated_client, academic_year):
        """无名额时返回空列表"""
        resp = authenticated_client.get(
            f"/api/v1/teachers/quotas/by-year/{academic_year.id}/"
        )
        assert resp.status_code == 200
        assert resp.data["data"] == []

    def test_by_year_student_can_read(
        self, student_client, teacher_profile, academic_year
    ):
        """读契约：学生可按学年查询汇总名额（选导师必需），不再 403。"""
        TeacherQuota.objects.create(
            academic_year=academic_year, teacher=teacher_profile, max_quota=5
        )
        resp = student_client.get(
            f"/api/v1/teachers/quotas/by-year/{academic_year.id}/"
        )
        assert resp.status_code == 200
        assert len(resp.data["data"]) == 1
        assert resp.data["data"][0]["max_quota"] == 5


@pytest.mark.django_db
class TestTeacherQuotaBatchAPI:
    """批量设置名额 API 测试"""

    def test_batch_set_success(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """管理员批量设置名额"""
        # 第二个导师
        user2 = _make_teacher_user("teacher002", "0009")
        teacher2 = TeacherProfile.objects.create(
            user=user2, teacher_number="0009", name="李教授", college="CS"
        )
        resp = authenticated_client.post(
            "/api/v1/teachers/quotas/batch/",
            {
                "academic_year": academic_year.id,
                "quotas": [
                    {"teacher_id": teacher_profile.user_id, "max_quota": 5},
                    {"teacher_id": teacher2.user_id, "max_quota": 3},
                ],
            },
            format="json",
        )
        assert resp.status_code == 200
        assert len(resp.data["data"]) == 2

    def test_batch_set_update_existing(
        self, authenticated_client, teacher_profile, academic_year
    ):
        """批量设置已存在的名额会更新"""
        TeacherQuota.objects.create(
            academic_year=academic_year,
            teacher=teacher_profile,
            max_quota=1,
        )
        resp = authenticated_client.post(
            "/api/v1/teachers/quotas/batch/",
            {
                "academic_year": academic_year.id,
                "quotas": [
                    {"teacher_id": teacher_profile.user_id, "max_quota": 10},
                ],
            },
            format="json",
        )
        assert resp.status_code == 200
        assert resp.data["data"][0]["max_quota"] == 10

    def test_batch_set_student_forbidden(self, student_client, academic_year):
        """学生不能批量设置名额（403）"""
        resp = student_client.post(
            "/api/v1/teachers/quotas/batch/",
            {
                "academic_year": academic_year.id,
                "quotas": [{"teacher_id": 1, "max_quota": 5}],
            },
            format="json",
        )
        assert resp.status_code == 403

    def test_batch_set_empty_quotas(
        self, authenticated_client, academic_year
    ):
        """空 quotas 列表返回 400（min_length=1）"""
        resp = authenticated_client.post(
            "/api/v1/teachers/quotas/batch/",
            {"academic_year": academic_year.id, "quotas": []},
            format="json",
        )
        assert resp.status_code == 400

    def test_batch_set_missing_field(self, authenticated_client):
        """缺少字段返回 400"""
        resp = authenticated_client.post(
            "/api/v1/teachers/quotas/batch/",
            {"quotas": [{"teacher_id": 1, "max_quota": 5}]},
            format="json",
        )
        assert resp.status_code == 400

    def test_batch_set_invalid_quota(
        self, authenticated_client, academic_year, teacher_profile
    ):
        """quotas 中 max_quota 超限返回 400"""
        resp = authenticated_client.post(
            "/api/v1/teachers/quotas/batch/",
            {
                "academic_year": academic_year.id,
                "quotas": [
                    {"teacher_id": teacher_profile.user_id, "max_quota": 200},
                ],
            },
            format="json",
        )
        assert resp.status_code == 400

    def test_batch_set_missing_teacher_id(
        self, authenticated_client, academic_year
    ):
        """quotas 缺少 teacher_id 返回 400"""
        resp = authenticated_client.post(
            "/api/v1/teachers/quotas/batch/",
            {
                "academic_year": academic_year.id,
                "quotas": [{"max_quota": 5}],
            },
            format="json",
        )
        assert resp.status_code == 400
