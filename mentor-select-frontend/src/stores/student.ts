import { defineStore } from 'pinia'
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import {
  SystemState,
  ApplicationStatus,
  StudentStatus,
  UserRole,
  type TeacherInfo,
  type HistoryEntry,
  type StudentInfo,
} from '@/types'
import { useSharedStore } from './shared'
import { useAuthStore } from './auth'
import { useAcademicYearFilter } from '@/composables/useAcademicYearFilter'
import { submitApplicationApi, cancelApplicationApi, updateStudentPhoneApi } from '@/api/write-api'
import { refreshApplications, refreshTeacherDirectory } from '@/api/data-loader'
import { errorStatus } from '@/api/http'

export const useStudentStore = defineStore('student', () => {
  const sharedStore = useSharedStore()
  const authStore = useAuthStore()
  const { systemState, applications, teachers } = storeToRefs(sharedStore)

  /* R9-10：学生仅可见当前 ACTIVE 学年的业务数据 */
  const {
    currentApplications,
    currentAdmissions,
    currentAnnouncements,
  } = useAcademicYearFilter()

  /* 当前登录学生 ID — 从 authStore 动态读取，支持多账号切换 */
  const currentStudentId = computed(() =>
    authStore.user?.role === UserRole.STUDENT ? authStore.user.id : 1,
  )

  /* 当前学生 — 从共享 store（当前标签页内存，服务端权威数据）动态读取 */
  const currentStudent = computed<StudentInfo | undefined>(
    () =>
      sharedStore.students.find((s) => s.id === currentStudentId.value) ??
      sharedStore.students[0],
  )

  /* 当前学生的第一轮申请 */
  const myFirstRoundApplication = computed(() => {
    const student = currentStudent.value
    return student
      ? currentApplications.value.find((app) => app.studentId === student.id && app.round === 1)
      : undefined
  })

  /* 当前学生的第二轮申请 */
  const mySecondRoundApplication = computed(() => {
    const student = currentStudent.value
    return student
      ? currentApplications.value.find((app) => app.studentId === student.id && app.round === 2)
      : undefined
  })

  /* 当前学生的录取记录 */
  const myAdmission = computed(() => {
    const student = currentStudent.value
    return student
      ? currentAdmissions.value.find((adm) => adm.studentId === student.id)
      : undefined
  })

  /* 持久化历史从服务端的当前申请与录取记录派生，登录或刷新后仍可查询。 */
  const history = computed<HistoryEntry[]>(() => {
    const student = currentStudent.value
    if (!student) return []

    const applicationEntries = currentApplications.value
      .filter((app) => app.studentId === student.id)
      .map((app): HistoryEntry => {
        const status = {
          [ApplicationStatus.PENDING]: '待审核',
          [ApplicationStatus.ACCEPTED]: '已录取',
          [ApplicationStatus.REJECTED]: '已拒绝',
          [ApplicationStatus.CANCELLED]: '已取消',
        }[app.status]
        return {
          id: app.id,
          round: app.round === 1 ? '第一轮' : '第二轮',
          teacherName: getTeacherById(app.teacherId)?.name ?? '未知导师',
          status,
          action: app.updatedAt !== app.createdAt ? '更新志愿' : '提交志愿',
          timestamp: app.updatedAt || app.createdAt,
        }
      })

    const admissionEntries = currentAdmissions.value
      .filter((admission) => admission.studentId === student.id)
      .map((admission): HistoryEntry => ({
        id: 1_000_000 + admission.id,
        round: '最终分配',
        teacherName: getTeacherById(admission.teacherId)?.name ?? '未知导师',
        status: '已分配',
        action: admission.source,
        timestamp: admission.createdAt,
      }))

    return [...applicationEntries, ...admissionEntries].sort(
      (a, b) => new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime(),
    )
  })

  /* 学生个人状态 — 对应 PROJECT.md 5.2 六种状态 */
  const studentStatus = computed<StudentStatus>(() => {
    if (myFirstRoundApplication.value?.status === ApplicationStatus.ACCEPTED) {
      return StudentStatus.ACCEPTED
    }
    // An Admission row means a placement has already been made, including
    // administrator manual allocation; source describes how it was made.
    if (myAdmission.value) return StudentStatus.ROUND2_MATCHED

    if (systemState.value === SystemState.INIT) return StudentStatus.NOT_SUBMITTED

    if (systemState.value === SystemState.FIRST_ROUND_OPEN) {
      /* 第一轮开放期：已提交申请 → 待审核；未提交 → 未填报 */
      if (myFirstRoundApplication.value) return StudentStatus.WAITING_REVIEW
      return StudentStatus.NOT_SUBMITTED
    }

    if (systemState.value === SystemState.TEACHER_REVIEW) {
      if (myFirstRoundApplication.value) return StudentStatus.WAITING_REVIEW
      return StudentStatus.NOT_SUBMITTED
    }

    if (systemState.value === SystemState.SECOND_ROUND_OPEN) {
      return StudentStatus.REJECTED
    }

    if (systemState.value === SystemState.FINISHED) {
      return StudentStatus.WAITING_ASSIGNMENT
    }

    return StudentStatus.NOT_SUBMITTED
  })

  /* 是否第一轮被拒（可参加第二轮） */
  const isRejectedInRound1 = computed(() => {
    const app = myFirstRoundApplication.value
    return app?.status === ApplicationStatus.REJECTED
  })

  /* 是否第一轮已录取 */
  const isAcceptedInRound1 = computed(() => {
    const app = myFirstRoundApplication.value
    return app?.status === ApplicationStatus.ACCEPTED
  })

  /* 获取导师详情 */
  function getTeacherById(id: number): TeacherInfo | undefined {
    return teachers.value.find((t) => t.id === id)
  }

  /* 提交第一轮申请 — 调用真实 API */
  async function submitFirstRoundApplication(teacherId: number): Promise<void> {
    /* R1-01：仅在第一轮报名开放阶段允许提交/修改 */
    if (systemState.value !== SystemState.FIRST_ROUND_OPEN) return
    const current = myFirstRoundApplication.value
    try {
      await submitApplicationApi({
        academic_year: sharedStore.currentAcademicYearId,
        teacher: teacherId,
        round: 1,
        ...(current ? { version: current.version } : {}),
      })
    } catch (error) {
      if (errorStatus(error) === 409) {
        try {
          applications.value = await refreshApplications(sharedStore.currentAcademicYearId)
        } catch {
          // Keep the user's selected teacher in the open dialog if refresh fails.
        }
      }
      throw error
    }
    /* 志愿和导师申请人数均以服务端结果为准；已取消申请不计入人数。 */
    try {
      const [nextApplications, directory] = await Promise.all([
        refreshApplications(sharedStore.currentAcademicYearId),
        refreshTeacherDirectory(sharedStore.currentAcademicYearId),
      ])
      applications.value = nextApplications
      teachers.value = teachers.value.map((teacher) => {
        const current = directory.get(teacher.id)
        return current ? {
          ...teacher,
          maxQuota: current.max_quota ?? 0,
          currentAdmitted: current.admitted_count,
          applicantCount: current.applicant_count,
        } : teacher
      })
    } catch {
      /* ignore */
    }
  }

  /* R3-02: 提交第二轮申请 — 先到先得，后端立即创建 admission 占用名额 */
  async function submitSecondRoundApplication(
    teacherId: number,
  ): Promise<{ success: boolean; message: string }> {
    /* R3-01：仅在第二轮报名开放阶段允许选择导师 */
    if (systemState.value !== SystemState.SECOND_ROUND_OPEN) {
      return { success: false, message: '当前不在第二轮报名阶段' }
    }
    /* R3-05：第二轮每位学生只能选择一位导师 */
    if (mySecondRoundApplication.value) {
      return { success: false, message: '您已在第二轮选择了导师' }
    }
    /* R3-02：第一轮已录取的学生不可参加第二轮 */
    if (isAcceptedInRound1.value) {
      return { success: false, message: '您已在第一轮被录取，无需参加第二轮' }
    }
    const teacher = getTeacherById(teacherId)
    if (!teacher) return { success: false, message: '导师不存在' }

    try {
      await submitApplicationApi({
        academic_year: sharedStore.currentAcademicYearId,
        teacher: teacherId,
        round: 2,
      })
      /* 写入成功 → 从服务端重新拉取（server authority）。
       * 第二轮提交会立即占用名额，因此必须整轮刷新（申请 + 录取 + 导师汇总名额），
       * 不再额外单独请求 applications（那会重复一次同样的请求）。 */
      try {
        await sharedStore.loadFromServer(authStore.user?.role ?? null)
      } catch {
        /* ignore */
      }
      return { success: true, message: '申请成功，已占用一个名额' }
    } catch {
      /* The HTTP interceptor displays the server reason. */
      return { success: false, message: '提交失败，请稍后重试' }
    }
  }

  /* R3-06: 取消第二轮申请 — 释放名额，允许重新选择其他导师 */
  async function cancelSecondRoundApplication(): Promise<{
    success: boolean
    message: string
    conflict?: boolean
  }> {
    const app = mySecondRoundApplication.value
    if (!app) {
      return { success: false, message: '您没有第二轮申请可取消' }
    }
    try {
      await cancelApplicationApi(app.id, app.version)
      /* 刷新数据 — R3-07: 取消后释放名额（同样整轮刷新，避免重复请求） */
      try {
        await sharedStore.loadFromServer(authStore.user?.role ?? null)
      } catch {
        /* ignore */
      }
      return { success: true, message: '取消成功，名额已释放' }
    } catch (error) {
      if (errorStatus(error) === 409) {
        try {
          await sharedStore.loadFromServer(authStore.user?.role ?? null)
        } catch {
          // Keep the current UI if refresh is temporarily unavailable.
        }
        return {
          success: false,
          conflict: true,
          message: '申请状态已更新，最新数据已刷新',
        }
      }
      return { success: false, message: '取消失败，请稍后重试' }
    }
  }

  async function updatePhone(phone: string): Promise<void> {
    /* 调用 v2 后端 API 写入数据库，成功后同步本地缓存 */
    const student = sharedStore.students.find((s) => s.id === currentStudentId.value)
    if (!student?.studentPk) {
      return
    }
    await updateStudentPhoneApi(student.studentPk, { phone })
    /* API 写入成功后再更新本地数据 */
    student.phone = phone
  }

  return {
    currentStudent,
    systemState,
    /* R9-10：学生仅可见当前 ACTIVE 学年的业务数据 */
    applications: currentApplications,
    admissions: currentAdmissions,
    announcements: currentAnnouncements,
    history,
    teachers,
    myFirstRoundApplication,
    mySecondRoundApplication,
    myAdmission,
    studentStatus,
    isRejectedInRound1,
    isAcceptedInRound1,
    getTeacherById,
    submitFirstRoundApplication,
    submitSecondRoundApplication,
    cancelSecondRoundApplication,
    updatePhone,
  }
})
