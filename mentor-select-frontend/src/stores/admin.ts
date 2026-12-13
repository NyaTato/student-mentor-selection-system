import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { storeToRefs } from 'pinia'
import {
  SystemState,
  ApplicationStatus,
  AccountStatus,
  LogType,
  AutoAssignmentStatus,
  type StudentInfo,
  type TeacherInfo,
  type AdminInfo,
  type Announcement,
  type LogEntry,
  type ImportLog,
  type SystemStateSchedule,
} from '@/types'
import { useSharedStore } from './shared'
import { useAuthStore } from './auth'
import { useAcademicYearFilter } from '@/composables/useAcademicYearFilter'
import {
  forwardStateApi,
  rollbackStateApi,
  updateScheduleApi,
  toggleAutoScheduleApi,
  createAnnouncementApi,
  updateAnnouncementApi,
  publishAnnouncementApi,
  unpublishAnnouncementApi,
  deleteAnnouncementApi,
  createStudentApi,
  updateStudentApi,
  deleteStudentApi,
  createTeacherApi,
  updateTeacherApi,
  deleteTeacherApi,
  createAdminApi,
  updateAdminApi,
  deleteAdminApi,
  disableUserApi,
  enableUserApi,
  batchSetQuotaApi,
  manualAssignApi,
  previewAutoAssignApi,
  runAutoAssignApi,
  revokeAutoAssignApi,
  uploadExcelApi,
  resetPasswordApi,
  batchSetUserStatusApi,
  createAcademicYearApi,
  activateAcademicYearApi,
  closeAcademicYearApi,
  type UpdateScheduleBody,
  type AutoAssignPreviewResult,
} from '@/api/write-api'
import {
  refreshSystemState,
  refreshStudents,
  refreshTeachersWithAccountStatus,
  refreshAdmins,
  refreshAnnouncements,
  refreshAdmissions,
  refreshAutoAssignmentLogs,
  refreshTeacherDirectory,
  refreshImportTasks,
  refreshImportLogs,
} from '@/api/data-loader'

export const useAdminStore = defineStore('admin', () => {
  const sharedStore = useSharedStore()
  /* 角色显式传给加载器（避免 shared store 反向 import auth store 形成循环依赖） */
  const authStore = useAuthStore()
  const {
    systemState,
    currentAcademicYearId,
    academicYears,
    systemStateSchedule,
    stateHistory,
    autoAssignmentLogs,
    importTasks,
    importLogs,
    students,
    teachers,
    admins,
    applications,
    admissions,
    announcements,
    logs,
  } = storeToRefs(sharedStore)

  /* R9-09：按 currentAcademicYearId 过滤的业务数据视图 */
  const {
    currentApplications,
    currentAdmissions,
    currentAnnouncements,
  } = useAcademicYearFilter()

  /* ========== 系统状态（PROJECT.md 4.1 — 6 状态） ========== */
  const stateLabel: Record<SystemState, string> = {
    [SystemState.INIT]: '未开启',
    [SystemState.FIRST_ROUND_OPEN]: '第一轮填报中',
    [SystemState.TEACHER_REVIEW]: '导师筛选阶段',
    [SystemState.SECOND_ROUND_OPEN]: '第二轮报名中',
    [SystemState.AUTO_ASSIGN]: '自动分配中',
    [SystemState.FINISHED]: '结束',
  }

  const currentStateLabel = computed(() =>
    currentAcademicYearId.value > 0 ? stateLabel[systemState.value] : '未配置学年',
  )

  /* 状态推进顺序（PROJECT.md 4.2 — 含 AUTO_ASSIGN） */
  const stateOrder: SystemState[] = [
    SystemState.INIT,
    SystemState.FIRST_ROUND_OPEN,
    SystemState.TEACHER_REVIEW,
    SystemState.SECOND_ROUND_OPEN,
    SystemState.AUTO_ASSIGN,
    SystemState.FINISHED,
  ]

  const nextState = computed(() => {
    const idx = stateOrder.indexOf(systemState.value)
    if (idx < 0 || idx >= stateOrder.length - 1) return null
    return stateOrder[idx + 1]
  })

  /* 上一状态（PROJECT.md 4.5 — 逐级回退） */
  const previousState = computed(() => {
    const idx = stateOrder.indexOf(systemState.value)
    if (idx <= 0) return null
    return stateOrder[idx - 1]
  })

  const canAdvanceState = computed(() => currentAcademicYearId.value > 0 && nextState.value !== null)
  const canRollbackState = computed(() => currentAcademicYearId.value > 0 && previousState.value !== null)
  const stateTransitionError = ref('')

  /* ========== 状态推进（PROJECT.md 4.2） ========== */
  async function advanceState(): Promise<boolean> {
    stateTransitionError.value = ''
    if (currentAcademicYearId.value <= 0) {
      stateTransitionError.value = '请先创建并选择学年，再推进系统阶段。'
      return false
    }
    if (!nextState.value) {
      stateTransitionError.value = '系统已处于最后阶段，无法继续推进。'
      return false
    }
    /* 前置条件校验（PROJECT.md 4.2） */
    if (systemState.value === SystemState.INIT) {
      if (teachers.value.length === 0 || students.value.length === 0) {
        stateTransitionError.value = '至少需要一名已登记导师和一名学生后才能开启第一轮。'
        return false
      }
    }
    try {
      await forwardStateApi({ academic_year: currentAcademicYearId.value })
      const yearId = currentAcademicYearId.value
      const { systemState: newState, schedule, history } = await refreshSystemState(yearId)
      systemState.value = newState
      if (schedule) systemStateSchedule.value = schedule
      stateHistory.value = history
      return true
    } catch (err) {
      stateTransitionError.value = err instanceof Error
        ? err.message
        : '状态推进失败，请检查系统状态与待审核申请。'
      return false
    }
  }

  /* ========== 状态回退（PROJECT.md 4.5 / R12-01 ~ R12-08） ========== */
  async function rollbackState(reason: string): Promise<boolean> {
    if (currentAcademicYearId.value <= 0) return false
    if (!previousState.value) return false
    /* R12-03：回退原因必填，最少 10 字符 */
    if (!reason || reason.trim().length < 10) return false
    try {
      await rollbackStateApi({ academic_year: currentAcademicYearId.value, reason })
      const yearId = currentAcademicYearId.value
      const { systemState: newState, schedule, history } = await refreshSystemState(yearId)
      systemState.value = newState
      if (schedule) systemStateSchedule.value = schedule
      stateHistory.value = history
      return true
    } catch (err) {
      return false
    }
  }

  /* ========== 自动时间切换（PROJECT.md 4.4 / R13-01 ~ R13-08） ========== */
  async function updateSchedule(data: Partial<SystemStateSchedule>): Promise<boolean> {
    if (currentAcademicYearId.value <= 0) return false
    try {
      const body: UpdateScheduleBody = {
        academic_year: currentAcademicYearId.value,
      }
      if (data.firstRoundStartAt !== undefined) body.first_round_start_at = data.firstRoundStartAt ?? undefined
      if (data.firstRoundEndAt !== undefined) body.first_round_end_at = data.firstRoundEndAt ?? undefined
      if (data.teacherReviewEndAt !== undefined) body.teacher_review_end_at = data.teacherReviewEndAt ?? undefined
      if (data.secondRoundEndAt !== undefined) body.second_round_end_at = data.secondRoundEndAt ?? undefined
      if (data.autoEnabled !== undefined) body.auto_enabled = data.autoEnabled
      await updateScheduleApi(body)
      const yearId = currentAcademicYearId.value
      const { systemState: newState, schedule, history } = await refreshSystemState(yearId)
      systemState.value = newState
      if (schedule) systemStateSchedule.value = schedule
      stateHistory.value = history
      return true
    } catch (err) {
      return false
    }
  }

  async function toggleAutoSwitch(enabled: boolean): Promise<boolean> {
    if (currentAcademicYearId.value <= 0) return false
    try {
      await toggleAutoScheduleApi({ academic_year: currentAcademicYearId.value, enabled })
      const yearId = currentAcademicYearId.value
      const { systemState: newState, schedule, history } = await refreshSystemState(yearId)
      systemState.value = newState
      if (schedule) systemStateSchedule.value = schedule
      stateHistory.value = history
      return true
    } catch (err) {
      return false
    }
  }

  function tickAutoTransition(): boolean {
    return false
  }

  /* ========== 统计数据 ========== */
  const stats = computed(() => ({
    studentCount: students.value.length,
    teacherCount: teachers.value.length,
    adminCount: admins.value.length,
    applicationCount: currentApplications.value.length,
    admissionCount: currentAdmissions.value.length,
    pendingApplicationCount: currentApplications.value.filter(
      (a) => a.status === ApplicationStatus.PENDING,
    ).length,
    unmatchedStudentCount: getUnmatchedStudents().length,
    publishedAnnouncementCount: currentAnnouncements.value.filter((a) => a.published).length,
  }))

  /* 未匹配学生 — 第二轮结束后仍无录取记录的学生（仅当前学年） */
  function getUnmatchedStudents(): StudentInfo[] {
    const admittedIds = new Set(currentAdmissions.value.map((a) => a.studentId))
    return students.value.filter((s) => !admittedIds.has(s.id))
  }

  const unmatchedStudents = computed(() => getUnmatchedStudents())

  /* ========== 学生管理（v2 — 一次性创建 User + Student，password 必填） ========== */
  async function addStudent(
    data: Omit<StudentInfo, 'id' | 'role'> & { password: string },
  ): Promise<{ success: boolean; generatedPassword?: string | null; error?: string; warning?: string }> {
    try {
      await createStudentApi({
        username: data.username,
        password: data.password,
        student_number: data.studentId,
        name: data.name,
        major: data.major,
        class_name: data.grade || '',
        department: data.department,
        phone: data.phone,
      })
    } catch (err) {
      return { success: false, error: err instanceof Error ? err.message : '新增学生失败，请检查信息后重试' }
    }
    try {
      students.value = (await refreshStudents(true)).map((s) => ({
        ...s,
        status: s.status ?? AccountStatus.DISABLED,
      }))
      return { success: true, generatedPassword: null }
    } catch (err) {
      return { success: true, generatedPassword: null, warning: '学生已新增，但列表刷新失败，请手动刷新确认' }
    }
  }

  async function updateStudent(id: number, data: Partial<StudentInfo>): Promise<boolean> {
    try {
      const student = students.value.find((s) => s.id === id)
      if (!student?.studentPk) {
        return false
      }
      await updateStudentApi(student.studentPk, {
        name: data.name,
        major: data.major,
        class_name: data.grade,
        department: data.department,
      })
      students.value = (await refreshStudents(true)).map((s) => ({
        ...s,
        status: s.status ?? AccountStatus.DISABLED,
      }))
      return true
    } catch (err) {
      return false
    }
  }

  /* 删除只调用物理删除接口；后端外键约束负责保护业务历史。 */
  async function deleteStudent(id: number): Promise<boolean> {
    try {
      const student = students.value.find((s) => s.id === id)
      if (!student?.studentPk) {
        return false
      }
      await deleteStudentApi(student.studentPk)
      students.value = (await refreshStudents(true)).map((s) => ({
        ...s,
        status: s.status ?? AccountStatus.DISABLED,
      }))
      return true
    } catch (err) {
      return false
    }
  }

  async function toggleStudentStatus(id: number, status: AccountStatus): Promise<boolean> {
    try {
      if (status === AccountStatus.DISABLED) {
        await disableUserApi(id)
      } else {
        await enableUserApi(id)
      }
      students.value = (await refreshStudents(true)).map((s) => ({
        ...s,
        status: s.status ?? AccountStatus.DISABLED,
      }))
      return true
    } catch (err) {
      return false
    }
  }

  /* ========== 导师管理（v2 — 一次性创建 User + Teacher，password 必填） ========== */
  async function addTeacher(
    data: Omit<TeacherInfo, 'id' | 'role'> & { password: string },
  ): Promise<{ success: boolean; generatedPassword?: string | null; error?: string; warning?: string }> {
    const academicYearId = currentAcademicYearId.value
    if (data.maxQuota > 0 && !academicYearId) {
      return { success: false, error: '当前没有可用学年，无法设置导师名额' }
    }
    try {
      await createTeacherApi({
        username: data.username,
        password: data.password,
        teacher_number: data.teacherNumber,
        name: data.name,
        college: data.department,
        title: data.title,
        research_area: data.researchArea,
        responsible_majors: data.responsibleMajors,
        profile: data.profile,
        graduation_direction: data.projectDirection,
        thesis_topic: data.researchTopics,
        student_requirement: data.requirements,
        ...(academicYearId
          ? { academic_year: academicYearId, max_quota: data.maxQuota }
          : {}),
      })
    } catch (err) {
      return { success: false, error: err instanceof Error ? err.message : '新增导师失败，请检查信息后重试' }
    }
    try {
      teachers.value = (await refreshTeachersWithAccountStatus(currentAcademicYearId.value)).map((t) => ({
        ...t,
        status: t.status ?? AccountStatus.DISABLED,
      }))
      return { success: true, generatedPassword: null }
    } catch (err) {
      return { success: true, generatedPassword: null, warning: '导师已新增，但列表刷新失败，请手动刷新确认' }
    }
  }

  async function updateTeacher(id: number, data: Partial<TeacherInfo>): Promise<boolean> {
    try {
      const teacher = teachers.value.find((t) => t.id === id)
      if (!teacher?.teacherPk) {
        return false
      }
      await updateTeacherApi(teacher.teacherPk, {
        name: data.name,
        college: data.department,
        title: data.title,
        research_area: data.researchArea,
        responsible_majors: data.responsibleMajors,
        profile: data.profile,
        graduation_direction: data.projectDirection,
        thesis_topic: data.researchTopics,
        student_requirement: data.requirements,
      })
      teachers.value = (await refreshTeachersWithAccountStatus(currentAcademicYearId.value)).map((t) => ({
        ...t,
        status: t.status ?? AccountStatus.DISABLED,
      }))
      return true
    } catch (err) {
      return false
    }
  }

  /* 设置招生名额 — BC-03：名额硬约束，校验层强制保证不低于已录取人数（保留 v1） */
  async function setTeacherQuota(id: number, maxQuota: number): Promise<boolean> {
    try {
      await batchSetQuotaApi({
        academic_year: currentAcademicYearId.value,
        quotas: [{ teacher_id: id, max_quota: maxQuota }],
      })
      teachers.value = (await refreshTeachersWithAccountStatus(currentAcademicYearId.value)).map((t) => ({
        ...t,
        status: t.status ?? AccountStatus.DISABLED,
      }))
      return true
    } catch (err) {
      return false
    }
  }

  async function refreshTeacherRecords(): Promise<void> {
    teachers.value = (await refreshTeachersWithAccountStatus(currentAcademicYearId.value)).map((teacher) => ({
      ...teacher,
      status: teacher.status ?? AccountStatus.DISABLED,
    }))
  }

  async function deleteTeacher(id: number): Promise<boolean> {
    try {
      const teacher = teachers.value.find((t) => t.id === id)
      if (!teacher?.teacherPk) {
        return false
      }
      await deleteTeacherApi(teacher.teacherPk)
      teachers.value = (await refreshTeachersWithAccountStatus(currentAcademicYearId.value)).map((t) => ({
        ...t,
        status: t.status ?? AccountStatus.DISABLED,
      }))
      return true
    } catch (err) {
      return false
    }
  }

  async function toggleTeacherStatus(id: number, status: AccountStatus): Promise<boolean> {
    try {
      if (status === AccountStatus.DISABLED) {
        await disableUserApi(id)
      } else {
        await enableUserApi(id)
      }
      teachers.value = (await refreshTeachersWithAccountStatus(currentAcademicYearId.value)).map((t) => ({
        ...t,
        status: t.status ?? AccountStatus.DISABLED,
      }))
      return true
    } catch (err) {
      return false
    }
  }

  async function batchSetAccountStatus(
    userIds: number[],
    status: AccountStatus.ACTIVE | AccountStatus.DISABLED,
  ) {
    const apiStatus = status === AccountStatus.ACTIVE ? 1 : 2
    const result = await batchSetUserStatusApi({ user_ids: userIds, status: apiStatus })
    const updatedIds = new Set(
      result.results.filter((row) => row.status === 'updated').map((row) => row.user_id),
    )
    students.value = students.value.map((student) =>
      updatedIds.has(student.id) ? { ...student, status } : student,
    )
    teachers.value = teachers.value.map((teacher) =>
      updatedIds.has(teacher.id) ? { ...teacher, status } : teacher,
    )
    return result
  }


  /* ========== 管理员管理（v2 — 一次性创建 User + Admin，password 必填） ========== */
  async function addAdmin(
    data: Omit<AdminInfo, 'id' | 'role'> & { password: string },
  ): Promise<{ success: boolean; generatedPassword?: string | null; error?: string; warning?: string }> {
    try {
      await createAdminApi({
        username: data.username,
        password: data.password,
        name: data.name,
      })
    } catch (err) {
      return { success: false, error: err instanceof Error ? err.message : '新增管理员失败，请检查信息后重试' }
    }
    try {
      admins.value = await refreshAdmins()
      return { success: true, generatedPassword: null }
    } catch (err) {
      return { success: true, generatedPassword: null, warning: '管理员已新增，但列表刷新失败，请手动刷新确认' }
    }
  }

  async function updateAdmin(id: number, data: Partial<AdminInfo>): Promise<boolean> {
    try {
      const admin = admins.value.find((a) => a.id === id)
      if (!admin?.adminPk) {
        return false
      }
      await updateAdminApi(admin.adminPk, {
        name: data.name,
      })
      admins.value = await refreshAdmins()
      return true
    } catch (err) {
      return false
    }
  }

  async function deleteAdmin(id: number): Promise<boolean> {
    try {
      const admin = admins.value.find((a) => a.id === id)
      if (!admin?.adminPk) {
        return false
      }
      await deleteAdminApi(admin.adminPk)
      admins.value = await refreshAdmins()
      return true
    } catch (err) {
      return false
    }
  }


  /* ========== 公告管理（R7-01 ~ R7-04） ========== */
  async function addAnnouncement(data: {
    title: string
    content: string
    published?: boolean
  }): Promise<number> {
    try {
      const res = await createAnnouncementApi({
        academic_year: currentAcademicYearId.value,
        title: data.title,
        content: data.content,
        is_published: data.published ?? false,
      })
      announcements.value = await refreshAnnouncements(currentAcademicYearId.value)
      return res.id ?? 0
    } catch (err) {
      return 0
    }
  }

  async function updateAnnouncement(
    id: number,
    data: Partial<Pick<Announcement, 'title' | 'content'>>,
  ): Promise<boolean> {
    try {
      await updateAnnouncementApi(id, {
        title: data.title,
        content: data.content,
      })
      announcements.value = await refreshAnnouncements(currentAcademicYearId.value)
      return true
    } catch (err) {
      return false
    }
  }

  async function toggleAnnouncementPublish(id: number): Promise<boolean> {
    const ann = announcements.value.find((a) => a.id === id)
    if (!ann) return false
    try {
      if (!ann.published) {
        await publishAnnouncementApi(id)
      } else {
        await unpublishAnnouncementApi(id)
      }
      announcements.value = await refreshAnnouncements(currentAcademicYearId.value)
      return true
    } catch (err) {
      return false
    }
  }

  async function deleteAnnouncement(id: number): Promise<boolean> {
    try {
      await deleteAnnouncementApi(id)
      announcements.value = await refreshAnnouncements(currentAcademicYearId.value)
      return true
    } catch (err) {
      return false
    }
  }

  /* ========== 人工分配（R8-01 ~ R8-05） ========== */

  /**
   * 管理员人工分配 — 服务端权威（server authority）。
   *
   * 旧实现是纯本地的：自己在内存里编一个 admission id、塞进数组、把导师
   * currentAdmitted++，再同步到 localStorage —— 刷新页面（或换台机器）
   * 一切都会消失，属于**伪造成功**：后端的录取表根本没有这条记录。
   *
   * 现在：
   *   1. POST /api/v2/assignments/manual-assign/ 让后端在事务里校验名额并落库；
   *   2. 只有后端返回成功，才从服务端重新拉取录取列表；
   *   3. 导师名额（admitted_count / remaining_quota）同样从服务端**汇总目录**重取 ——
   *      人工分配会占用名额，本地自增无法反映真实剩余。
   *
   * 任何一步失败都不修改本地业务状态（无乐观更新）。
   *
   * @returns 成功与否；失败原因由 http 拦截器提示（如名额已满 / 学生已匹配）
   */
  async function manualAssign(studentId: number, teacherId: number): Promise<boolean> {
    /* R8-03 / R8-02：本地预检只用于「明显的」非法操作提前返回，不作为权威判断
     * （真实约束由后端事务 + 唯一索引保证，避免前端重复提交造成的竞态）。 */
    /* 与 unmatchedStudents 使用同一「当前学年」视图，避免跨学年误判 */
    const isUnmatched = !currentAdmissions.value.some((a) => a.studentId === studentId)
    if (!isUnmatched) return false

    const teacher = teachers.value.find((t) => t.id === teacherId)
    if (!teacher) return false
    if (teacher.currentAdmitted >= teacher.maxQuota) return false

    const yearId = currentAcademicYearId.value
    if (!yearId) return false

    try {
      await manualAssignApi({
        academic_year: yearId,
        student: studentId,
        teacher: teacherId,
      })
    } catch {
      /* 错误已由 http 拦截器提示；本地状态保持不变 */
      return false
    }

    /* 写入成功 → 用服务端数据覆盖本地（server authority） */
    const [freshAdmissions, directory] = await Promise.all([
      refreshAdmissions(yearId),
      refreshTeacherDirectory(yearId),
    ])
    admissions.value = freshAdmissions

    /* 导师名额以服务端汇总值为准；拿不到汇总的导师保持原值不动 */
    teachers.value = teachers.value.map((t) => {
      const agg = directory.get(t.id)
      if (!agg) return t
      return {
        ...t,
        maxQuota: agg.max_quota ?? 0,
        currentAdmitted: agg.admitted_count,
      }
    })

    return true
  }

  /* ========== 自动分配（PROJECT.md 3.5 / R10-01 ~ R10-11） ========== */

  const autoAssignmentTeamGuard = ref<{
    yearId: number | null
    loading: boolean
    error: string
    blocked: boolean
    pendingTeamCount: number
    message: string
    teams: AutoAssignPreviewResult['team_issues']
  }>({ yearId: null, loading: false, error: '', blocked: false, pendingTeamCount: 0, message: '', teams: [] })
  let teamGuardRequest = 0

  async function refreshAutoAssignmentTeamGuard(): Promise<boolean> {
    const yearId = currentAcademicYearId.value
    const requestId = ++teamGuardRequest
    autoAssignmentTeamGuard.value = {
      ...autoAssignmentTeamGuard.value,
      yearId,
      loading: true,
      error: '',
    }
    try {
      const result = await previewAutoAssignApi({ academic_year: yearId })
      if (requestId !== teamGuardRequest || yearId !== currentAcademicYearId.value) return false
      autoAssignmentTeamGuard.value = {
        yearId,
        loading: false,
        error: '',
        blocked: result.team_assignment_blocked,
        pendingTeamCount: result.pending_team_count,
        message: result.team_block_message,
        teams: result.team_issues,
      }
      return true
    } catch {
      if (requestId === teamGuardRequest) {
        autoAssignmentTeamGuard.value = {
          yearId,
          loading: false,
          error: '无法读取队伍分配状态，请刷新后重试。',
          blocked: false,
          pendingTeamCount: 0,
          message: '',
          teams: [],
        }
      }
      return false
    }
  }

  /* 预览自动分配：返回预计可分配数量 + 前 5 名可分配导师 */
  const autoAssignPreview = computed(() => {
    const unmatched = getUnmatchedStudents()
    /* R10-03：按剩余名额降序；R10-04：名额相同按 teacher_number 升序 */
    const sorted = teachers.value
      .filter((t) => t.status === AccountStatus.ACTIVE && t.currentAdmitted < t.maxQuota)
      .map((t) => ({
        id: t.id,
        name: t.name,
        teacherNumber: t.teacherNumber,
        department: t.department,
        title: t.title,
        remaining: t.maxQuota - t.currentAdmitted,
        maxQuota: t.maxQuota,
        currentAdmitted: t.currentAdmitted,
      }))
      .sort((a, b) => b.remaining - a.remaining || a.teacherNumber.localeCompare(b.teacherNumber))

    const totalRemaining = sorted.reduce((sum, t) => sum + t.remaining, 0)
    return {
      totalCandidates: unmatched.length,
      assignableCount: Math.min(unmatched.length, totalRemaining),
      totalRemaining,
      isInsufficient: totalRemaining < unmatched.length,
      teamAssignmentBlocked:
        autoAssignmentTeamGuard.value.yearId !== currentAcademicYearId.value ||
        autoAssignmentTeamGuard.value.loading ||
        Boolean(autoAssignmentTeamGuard.value.error) ||
        autoAssignmentTeamGuard.value.blocked,
      teamGuardLoading: autoAssignmentTeamGuard.value.loading,
      teamGuardError: autoAssignmentTeamGuard.value.error,
      pendingTeamCount: autoAssignmentTeamGuard.value.pendingTeamCount,
      teamBlockMessage: autoAssignmentTeamGuard.value.message,
      teamIssues: autoAssignmentTeamGuard.value.teams,
      topTeachers: sorted.slice(0, 5),
      allTeachers: sorted,
    }
  })

  /* R10-10：并发控制 — 同一学年同时仅能有一个自动分配任务运行 */
  const isAutoAssignRunning = computed(
    () =>
      autoAssignmentLogs.value.some(
        (l) =>
          l.academicYearId === currentAcademicYearId.value &&
          l.status === AutoAssignmentStatus.RUNNING,
      ),
  )

  /* 执行自动分配（R10-01 ~ R10-11） */
  async function executeAutoAssign(): Promise<{
    success: boolean
    logId: number | null
    taskId?: number | null
    message: string
  }> {
    if (isAutoAssignRunning.value) {
      return { success: false, logId: null, message: '已有自动分配任务正在运行' }
    }
    if (autoAssignPreview.value.teamAssignmentBlocked) {
      return {
        success: false,
        logId: null,
        message: autoAssignPreview.value.teamGuardError || autoAssignPreview.value.teamBlockMessage || '请先读取并处理未完成的队伍分配状态',
      }
    }
    const preview = autoAssignPreview.value
    if (preview.totalCandidates === 0) {
      return { success: false, logId: null, message: '没有未匹配学生需要分配' }
    }
    try {
      const res = await runAutoAssignApi({
        academic_year: currentAcademicYearId.value,
      })
      const yearId = currentAcademicYearId.value
      autoAssignmentLogs.value = await refreshAutoAssignmentLogs(yearId)
      const logId = res.log_id ?? null
      if (res.task_id) {
        return { success: true, logId: null, taskId: res.task_id,
          message: `自动分配任务 #${res.task_id} 已排队，结果会在任务完成后更新` }
      }
      admissions.value = await refreshAdmissions(yearId)
      const { systemState: newState, schedule, history } = await refreshSystemState(yearId)
      systemState.value = newState
      if (schedule) systemStateSchedule.value = schedule
      stateHistory.value = history
      const assigned = res.assigned_count ?? 0
      const failed = res.failed_count ?? 0
      return {
        success: true,
        logId,
        message: `自动分配完成：成功 ${assigned} 人，失败 ${failed} 人`,
      }
    } catch (err) {
      const error = err as { response?: { data?: { message?: string; detail?: string } }; message?: string }
      return {
        success: false,
        logId: null,
        message: error.response?.data?.message || error.response?.data?.detail || error.message || '自动分配执行失败',
      }
    }
  }

  /* R10-08：撤销整批自动分配 */
  async function revokeAutoAssign(logId: number): Promise<boolean> {
    try {
      await revokeAutoAssignApi({
        academic_year: currentAcademicYearId.value,
        auto_assignment_log: logId,
      })
      const yearId = currentAcademicYearId.value
      admissions.value = await refreshAdmissions(yearId)
      autoAssignmentLogs.value = await refreshAutoAssignmentLogs(yearId)
      return true
    } catch (err) {
      return false
    }
  }

  /* ========== 学年管理（PROJECT.md 13 / R9-01 ~ R9-12） ========== */
  const currentAcademicYear = computed(
    () => academicYears.value.find((y) => y.id === currentAcademicYearId.value) ?? null,
  )

  /* R9-03：同时仅能有一个 ACTIVE 学年 */
  async function createAcademicYear(name: string): Promise<boolean> {
    /* R9-01：学年格式 YYYY-YYYY，结束年份 = 开始年份 + 1 */
    const match = /^(\d{4})-(\d{4})$/.exec(name)
    if (!match) return false
    const startYear = Number(match[1])
    const endYear = Number(match[2])
    if (endYear !== startYear + 1) return false
    try {
      await createAcademicYearApi({ name, start_year: startYear, end_year: endYear })
      await sharedStore.loadFromServer(authStore.user?.role ?? null)
      return true
    } catch (err) {
      return false
    }
  }

  /* R9-04 / R9-06：激活学年，前置 = 当前无 ACTIVE 或当前 ACTIVE = FINISHED */
  async function activateAcademicYear(id: number): Promise<boolean> {
    try {
      await activateAcademicYearApi(id)
      currentAcademicYearId.value = id
      await sharedStore.loadFromServer(authStore.user?.role ?? null)
      return true
    } catch (err) {
      return false
    }
  }

  /* R9-05：关闭学年，前置 = system_state = FINISHED */
  async function closeAcademicYear(id: number): Promise<boolean> {
    try {
      await closeAcademicYearApi(id)
      await sharedStore.loadFromServer(authStore.user?.role ?? null)
      return true
    } catch (err) {
      return false
    }
  }

  /* 切换当前查看的学年（管理员查看历史学年数据，只读） */
  async function switchAcademicYear(id: number): Promise<boolean> {
    const year = academicYears.value.find((y) => y.id === id)
    if (!year) return false
    try {
      currentAcademicYearId.value = id
      await sharedStore.loadFromServer(authStore.user?.role ?? null)
      return true
    } catch (err) {
      return false
    }
  }

  /* Excel 导入由后端校验并逐行事务处理；本地不模拟创建账号或任务。 */
  async function importExcel(file: File, role: number, previewToken?: string): Promise<number> {
    const academicYearId = currentAcademicYearId.value
    if (!academicYearId) throw new Error('请先选择有效学年')
    const task = await uploadExcelApi({ file, role, academic_year: academicYearId, preview_token: previewToken })
    void refreshImportTasks(academicYearId)
      .then((tasks) => { importTasks.value = tasks })
      .catch(() => undefined)
    return task.id
  }

  async function refreshImportHistoryForCurrentYear(): Promise<void> {
    const academicYearId = currentAcademicYearId.value
    if (!academicYearId) throw new Error('请先选择有效学年')
    importTasks.value = await refreshImportTasks(academicYearId)
  }

  async function refreshImportTaskLogs(taskId: number): Promise<void> {
    const nextLogs = await refreshImportLogs(taskId)
    importLogs.value = [...importLogs.value.filter((log) => log.taskId !== taskId), ...nextLogs]
  }

  async function resetAccountPassword(userId: number, newPassword: string): Promise<void> {
    await resetPasswordApi(userId, { new_password: newPassword })
  }
  function getImportLogsByTask(taskId: number): ImportLog[] {
    return importLogs.value.filter((l) => l.taskId === taskId)
  }

  /* 有剩余名额的导师 */
  const availableTeachers = computed(() =>
    teachers.value
      .filter((t) => t.status === AccountStatus.ACTIVE && t.currentAdmitted < t.maxQuota)
      .map((t) => ({
        id: t.id,
        name: t.name,
        department: t.department,
        title: t.title,
        remaining: t.maxQuota - t.currentAdmitted,
        maxQuota: t.maxQuota,
        currentAdmitted: t.currentAdmitted,
      })),
  )

  /* ========== 分配结果（R9-09：仅当前学年） ========== */
  const assignmentResults = computed(() =>
    currentAdmissions.value.map((adm) => {
      const student = students.value.find((s) => s.id === adm.studentId)
      const teacher = teachers.value.find((t) => t.id === adm.teacherId)
      return {
        admissionId: adm.id,
        studentId: adm.studentId,
        studentName: student?.name ?? '未知',
        studentNumber: student?.studentId ?? '-',
        major: student?.major ?? '-',
        department: student?.department ?? '-',
        teacherId: adm.teacherId,
        teacherName: teacher?.name ?? '未知',
        teacherDepartment: teacher?.department ?? '-',
        source: adm.source,
        assignedAt: adm.createdAt,
      }
    }),
  )

  /* ========== 日志 ========== */
  /* eslint-disable-next-line @typescript-eslint/no-unused-vars */
  function addLog(..._args: unknown[]) {
    /* 后端自动记录日志，此函数保留为 no-op 接口兼容 */
  }

  function getLogs(filter?: { type?: LogType }): LogEntry[] {
    if (!filter?.type) return logs.value
    return logs.value.filter((l) => l.type === filter.type)
  }

  /* 重置演示数据 */
  function resetDemo() {
    sharedStore.reset()
  }

  return {
    /* state */
    systemState,
    currentAcademicYearId,
    academicYears,
    systemStateSchedule,
    stateHistory,
    autoAssignmentLogs,
    importTasks,
    importLogs,
    students,
    teachers,
    admins,
    announcements,
    applications,
    admissions,
    logs,
    /* R9-09：按 currentAcademicYearId 过滤的业务数据视图 */
    currentApplications,
    currentAdmissions,
    currentAnnouncements,
    /* computed */
    currentStateLabel,
    nextState,
    previousState,
    canAdvanceState,
    canRollbackState,
    stateTransitionError,
    currentAcademicYear,
    isAutoAssignRunning,
    autoAssignPreview,
    autoAssignmentTeamGuard,
    refreshAutoAssignmentTeamGuard,
    stats,
    unmatchedStudents,
    availableTeachers,
    assignmentResults,
    /* state metadata */
    stateLabel,
    stateOrder,
    /* system state */
    advanceState,
    rollbackState,
    updateSchedule,
    toggleAutoSwitch,
    tickAutoTransition,
    /* students */
    addStudent,
    updateStudent,
    deleteStudent,
    toggleStudentStatus,
    /* teachers */
    addTeacher,
    updateTeacher,
    setTeacherQuota,
    refreshTeacherRecords,
    deleteTeacher,
    toggleTeacherStatus,
    batchSetAccountStatus,
    /* admins */
    addAdmin,
    updateAdmin,
    deleteAdmin,
    /* announcements */
    addAnnouncement,
    updateAnnouncement,
    toggleAnnouncementPublish,
    deleteAnnouncement,
    /* manual assignment */
    manualAssign,
    /* auto assignment */
    executeAutoAssign,
    revokeAutoAssign,
    /* academic year */
    createAcademicYear,
    activateAcademicYear,
    closeAcademicYear,
    switchAcademicYear,
    /* excel import */
    importExcel,
    refreshImportHistoryForCurrentYear,
    refreshImportTaskLogs,
    resetAccountPassword,
    getImportLogsByTask,
    /* logs */
    addLog,
    getLogs,
    /* demo */
    resetDemo,
  }
})
