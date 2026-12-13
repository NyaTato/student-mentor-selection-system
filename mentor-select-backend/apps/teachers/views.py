"""
导师管理视图
"""
from drf_spectacular.utils import extend_schema, extend_schema_view
from django.db.models import Case, Count, F, IntegerField, Q, Subquery, Value, When
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.common.enums import (
    ApplicationRound,
    ApplicationStatus,
    SystemStateValue,
    UserRole,
    UserStatus,
)
from apps.common.error_codes import ErrorCode
from apps.common.permissions import IsAdmin, IsAdminOrReadOnly, IsTeacher
from apps.common.query_params import AcademicYearQuerySerializer, parse_query
from apps.common.response import ApiResponse
from apps.common.viewsets import BaseApiResponseViewSet
from apps.teachers.serializers import (
    TeacherBatchUpdateSerializer,
    TeacherProfileCreateSerializer,
    TeacherProfileSerializer,
    TeacherProfileUpdateSerializer,
    TeacherQuotaBatchSerializer,
    TeacherQuotaSerializer,
)
from apps.teachers.models import Major
from apps.teachers.major_catalogue import CANONICAL_MAJOR_NAMES
from apps.teachers.services import TeacherProfileService, TeacherQuotaService
from apps.system.models import SystemState

teacher_profile_service = TeacherProfileService()
teacher_quota_service = TeacherQuotaService()


class MajorChoicesView(APIView):
    """Return the canonical major dictionary used by import and edit forms."""

    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    @extend_schema(tags=["导师管理"], summary="查询系统专业字典")
    def get(self, request):
        return ApiResponse.success(
            data=list(
                Major.objects.filter(name__in=CANONICAL_MAJOR_NAMES)
                .order_by("name").values("id", "name")
            ),
            message="查询成功",
        )


@extend_schema_view(
    list=extend_schema(tags=["导师管理"], summary="查询导师档案列表"),
    retrieve=extend_schema(tags=["导师管理"], summary="查询单个导师档案"),
    create=extend_schema(tags=["导师管理"], summary="创建导师档案"),
    update=extend_schema(tags=["导师管理"], summary="更新导师档案"),
    partial_update=extend_schema(tags=["导师管理"], summary="部分更新导师档案"),
    destroy=extend_schema(tags=["导师管理"], summary="删除导师档案"),
)
class TeacherProfileViewSet(BaseApiResponseViewSet):
    """导师档案 ViewSet"""

    queryset = teacher_profile_service.repository.get_queryset()
    serializer_class = TeacherProfileSerializer
    permission_classes = [IsAuthenticated, IsAdminOrReadOnly]

    def get_queryset(self):
        """支持按 teacher_number / name / college / research_area 过滤"""
        queryset = self.queryset
        # Public role reads must never expose disabled or inactive accounts.
        # Administrators retain the full directory for account management.
        if getattr(self.request.user, "role", None) != UserRole.ADMIN.value:
            queryset = queryset.filter(
                user__status=UserStatus.ACTIVE.value,
                user__is_active=True,
            )
            if getattr(self.request.user, "role", None) == UserRole.STUDENT.value:
                from apps.students.models import StudentProfile
                from apps.teachers.services import TeacherProfileService
                student_major = StudentProfile.objects.filter(
                    user_id=self.request.user.pk,
                ).values_list("major", flat=True).first()
                normalized = TeacherProfileService.normalize_major(student_major or "")
                queryset = queryset.filter(majors__normalized_name=normalized) if normalized else queryset.none()
        params = self.request.query_params
        keyword = params.get("keyword")
        college = params.get("college")
        research_area = params.get("research_area")

        if keyword:
            from django.db.models import Q

            queryset = queryset.filter(
                Q(teacher_number__icontains=keyword) | Q(name__icontains=keyword)
            )
        if college:
            queryset = queryset.filter(college__icontains=college)
        if research_area:
            queryset = queryset.filter(research_area__icontains=research_area)
        return queryset

    def get_serializer_class(self):
        if self.action == "create":
            return TeacherProfileCreateSerializer
        if self.action in ("update", "partial_update"):
            return TeacherProfileUpdateSerializer
        return TeacherProfileSerializer

    def perform_create(self, serializer):
        instance = teacher_profile_service.create(serializer.validated_data)
        serializer.instance = instance

    def perform_update(self, serializer):
        instance = teacher_profile_service.update(
            serializer.instance.user_id, serializer.validated_data
        )
        serializer.instance = instance

    def perform_destroy(self, instance):
        teacher_profile_service.delete(instance.user_id)

    @action(
        detail=False, methods=["post"], url_path="batch-update-preview",
        permission_classes=[IsAuthenticated, IsAdmin],
    )
    def batch_update_preview(self, request):
        serializer = TeacherBatchUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        rows = teacher_profile_service.batch_preview(
            data["teacher_ids"], data["changes"],
            academic_year_id=data.get("academic_year"),
            filters=data.get("filters"),
        )
        return ApiResponse.success(data={
            "teachers": rows,
            "selected_count": len(rows),
            "ready_count": sum(row["status"] == "ready" for row in rows),
            "excluded_count": sum(row["status"] == "excluded" for row in rows),
            "changes": data["changes"],
        }, message="预览生成成功")

    @action(
        detail=False, methods=["post"], url_path="batch-update",
        permission_classes=[IsAuthenticated, IsAdmin],
    )
    def batch_update(self, request):
        if request.data.get("confirm") is not True:
            return ApiResponse.error(
                code=ErrorCode.PARAM_INVALID,
                message="请确认预览内容后再提交",
                http_status_code=400,
            )
        serializer = TeacherBatchUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        audit, results = teacher_profile_service.batch_update(
            actor=request.user,
            teacher_ids=data["teacher_ids"],
            changes=data["changes"],
            academic_year_id=data.get("academic_year"),
            filters=data.get("filters"),
        )
        success_count = sum(row["status"] == "success" for row in results)
        return ApiResponse.success(data={
            "audit_id": audit.pk,
            "success_count": success_count,
            "failure_count": len(results) - success_count,
            "results": results,
        }, message=f"批量更新完成：成功 {success_count} 位，失败 {len(results) - success_count} 位")

    @extend_schema(
        tags=["导师管理"],
        summary="查询当前登录导师的档案",
        responses={200: TeacherProfileSerializer},
    )
    @action(
        detail=False,
        methods=["get", "patch"],
        permission_classes=[IsAuthenticated, IsTeacher],
        url_path="me",
    )
    def me(self, request, *args, **kwargs):
        """导师查看或更新自己的档案。"""
        profile = teacher_profile_service.get_by_user_id(request.user.id)
        if request.method == "PATCH":
            serializer = TeacherProfileUpdateSerializer(profile, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            profile = teacher_profile_service.update(profile.user_id, serializer.validated_data)
            return ApiResponse.success(data=TeacherProfileSerializer(profile).data, message="更新成功")
        serializer = self.get_serializer(profile)
        return ApiResponse.success(data=serializer.data, message="查询成功")

    @extend_schema(
        tags=["导师管理"],
        summary="导师目录（含汇总名额，供学生选导师使用）",
        responses={200: dict},
    )
    @action(
        detail=False,
        methods=["get"],
        permission_classes=[IsAuthenticated, IsAdminOrReadOnly],
        url_path="directory",
    )
    def directory(self, request, *args, **kwargs):
        """导师目录：已认证即可访问（学生选导师必需）

        只暴露**汇总**名额信息（admitted_count / remaining_quota + max_quota），
        不包含任何学生明细（学生数量之外的个体信息一律不返回），
        用于前端按角色展示「剩余名额」。
        """
        data = parse_query(AcademicYearQuerySerializer, request.query_params)
        academic_year_id = data.get("academic_year")
        if not academic_year_id:
            return ApiResponse.error(
                code=ErrorCode.PARAM_MISSING, message="缺少 academic_year 参数"
            )

        quota_map = {
            row["teacher_id"]: row
            for row in teacher_quota_service.repository.list_with_remaining(
                academic_year_id
            )
        }

        # Only count real application rows for the current academic year's
        # effective round. Rejected rows remain applications in that round;
        # cancellation removes the application through the business service.
        # Counts are distinct students and are deliberately separate from
        # admitted_count, which is the authoritative quota metric.
        current_state = Subquery(
            SystemState.objects.filter(academic_year_id=academic_year_id)
            .values("current_state")[:1]
        )
        effective_round = Case(
            When(
                _current_state__in=(
                    SystemStateValue.FIRST_ROUND_OPEN,
                    SystemStateValue.TEACHER_REVIEW,
                ),
                then=Value(ApplicationRound.FIRST_ROUND),
            ),
            When(
                _current_state__in=(
                    SystemStateValue.SECOND_ROUND_OPEN,
                    SystemStateValue.AUTO_ASSIGN,
                    SystemStateValue.FINISHED,
                ),
                then=Value(ApplicationRound.SECOND_ROUND),
            ),
            default=Value(-1),
            output_field=IntegerField(),
        )

        payload = []
        public_profiles = teacher_profile_service.repository.get_queryset().filter(
            user__status=UserStatus.ACTIVE.value,
            user__is_active=True,
        ).annotate(_current_state=current_state).annotate(
            _effective_round=effective_round
        ).annotate(
            applicant_count=Count(
                "applications__student_id",
                filter=(
                    Q(applications__academic_year_id=academic_year_id)
                    & Q(applications__round=F("_effective_round"))
                    & ~Q(applications__status=ApplicationStatus.CANCELLED.value)
                ),
                distinct=True,
            ),
            pending_count=Count(
                "applications__student_id",
                filter=(
                    Q(applications__academic_year_id=academic_year_id)
                    & Q(applications__round=F("_effective_round"))
                    & Q(applications__status=ApplicationStatus.PENDING.value)
                ),
                distinct=True,
            ),
            round_admitted_count=Count(
                "applications__student_id",
                filter=(
                    Q(applications__academic_year_id=academic_year_id)
                    & Q(applications__round=F("_effective_round"))
                    & Q(applications__status=ApplicationStatus.APPROVED.value)
                ),
                distinct=True,
            ),
            rejected_count=Count(
                "applications__student_id",
                filter=(
                    Q(applications__academic_year_id=academic_year_id)
                    & Q(applications__round=F("_effective_round"))
                    & Q(applications__status=ApplicationStatus.REJECTED.value)
                ),
                distinct=True,
            ),
        )
        if getattr(request.user, "role", None) == UserRole.STUDENT.value:
            from apps.students.models import StudentProfile
            from apps.teachers.services import TeacherProfileService
            student_major = StudentProfile.objects.filter(
                user_id=request.user.pk,
            ).values_list("major", flat=True).first()
            normalized = TeacherProfileService.normalize_major(student_major or "")
            public_profiles = public_profiles.filter(majors__normalized_name=normalized) if normalized else public_profiles.none()
        for profile in public_profiles:
            quota = quota_map.get(profile.user_id)
            payload.append({
                "teacher_id": profile.user_id,
                "teacher_number": profile.teacher_number,
                "name": profile.name,
                "college": profile.college,
                "title": profile.title,
                "research_area": profile.research_area,
                "responsible_majors": list(profile.majors.values_list("name", flat=True)),
                "profile": profile.profile,
                "contact": profile.profile,
                "graduation_direction": profile.graduation_direction,
                "thesis_topic": profile.thesis_topic,
                "student_requirement": profile.student_requirement,
                # 汇总名额：未配置名额 -> has_quota=False，remaining_quota=0（视为已关闭）
                "has_quota": quota is not None,
                "max_quota": quota["max_quota"] if quota else None,
                "admitted_count": quota["admitted_count"] if quota else 0,
                "remaining_quota": quota["remaining_quota"] if quota else 0,
                "applicant_count": profile.applicant_count,
                "effective_applicant_count": profile.applicant_count,
                "pending_count": profile.pending_count,
                "round_admitted_count": profile.round_admitted_count,
                "rejected_count": profile.rejected_count,
            })
        return ApiResponse.success(data=payload, message="查询成功")


@extend_schema_view(
    list=extend_schema(tags=["导师管理"], summary="查询导师名额列表"),
    retrieve=extend_schema(tags=["导师管理"], summary="查询单个导师名额"),
    create=extend_schema(tags=["导师管理"], summary="创建导师名额"),
    update=extend_schema(tags=["导师管理"], summary="更新导师名额"),
    partial_update=extend_schema(tags=["导师管理"], summary="部分更新导师名额"),
    destroy=extend_schema(tags=["导师管理"], summary="删除导师名额"),
)
class TeacherQuotaViewSet(BaseApiResponseViewSet):
    """导师名额 ViewSet"""

    queryset = teacher_quota_service.repository.get_queryset()
    serializer_class = TeacherQuotaSerializer
    permission_classes = [IsAuthenticated, IsAdmin]

    def get_permissions(self):
        """允许已知业务角色读取名额，写操作仅管理员。"""
        if self.action in ("list", "retrieve", "by_year"):
            # IsAuthenticated alone would also admit accounts with an invalid
            # or future role value and expose quota aggregates.
            return [IsAdminOrReadOnly()]
        return [IsAuthenticated(), IsAdmin()]

    # 说明：查询接口对已认证用户开放是**有意的读契约**（学生选导师需要看到
    # 汇总剩余名额）；写操作（create/update/destroy/batch_set）严格保持 IsAdmin。

    def get_queryset(self):
        """支持按 academic_year / teacher 过滤"""
        queryset = self.queryset
        params = self.request.query_params
        academic_year = params.get("academic_year")
        teacher = params.get("teacher")

        if academic_year:
            queryset = queryset.filter(academic_year_id=academic_year)
        if teacher:
            queryset = queryset.filter(teacher_id=teacher)
        return queryset

    def perform_create(self, serializer):
        instance = teacher_quota_service.create(serializer.validated_data)
        serializer.instance = instance

    def perform_update(self, serializer):
        instance = teacher_quota_service.update(
            serializer.instance.id, serializer.validated_data
        )
        serializer.instance = instance

    def perform_destroy(self, instance):
        teacher_quota_service.delete(instance.id)

    @extend_schema(
        tags=["导师管理"],
        summary="按学年查询所有导师名额",
        responses={200: TeacherQuotaSerializer},
    )
    @action(
        detail=False,
        methods=["get"],
        url_path="by-year/(?P<year_id>[0-9]+)",
    )
    def by_year(self, request, year_id=None, *args, **kwargs):
        """按学年查询所有导师名额"""
        quotas = teacher_quota_service.list_by_year(int(year_id))
        serializer = self.get_serializer(quotas, many=True)
        return ApiResponse.success(data=serializer.data, message="查询成功")

    @extend_schema(
        tags=["导师管理"],
        summary="批量设置导师名额",
        request=TeacherQuotaBatchSerializer,
        responses={200: TeacherQuotaSerializer},
    )
    @action(
        detail=False,
        methods=["post"],
        url_path="batch",
        permission_classes=[IsAuthenticated, IsAdmin],
    )
    def batch_set(self, request, *args, **kwargs):
        """批量设置导师名额"""
        serializer = TeacherQuotaBatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        instances = teacher_quota_service.batch_set_quota(
            academic_year_id=serializer.validated_data["academic_year"],
            quotas=serializer.validated_data["quotas"],
        )
        result_serializer = TeacherQuotaSerializer(instances, many=True)
        return ApiResponse.success(
            data=result_serializer.data, message="批量设置成功"
        )
