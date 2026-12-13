import { requestV2 } from './http'

export type TeamStatus = 1 | 2
export type TeamInvitationStatus = 1 | 2 | 3 | 4 | 5
export type TeamApplicationStatus = 1 | 2 | 3 | 4

export interface TeamMember {
  student_id: number
  name: string
  student_number: string
  class_name: string
  major?: string
  first_round_application_status?: 1 | 2 | 3 | 4 | null
  second_round_application_status?: 1 | 2 | 3 | 4 | null
  role: 1 | 2
  role_display: string
  joined_at: string
}

export interface TeamApplication {
  id: number
  team: number
  team_no: string
  leader_name: string
  round: 1 | 2
  round_display: string
  teacher_id: number
  teacher_name: string
  status: TeamApplicationStatus
  status_display: string
  auto_approved?: boolean
  integrity_warning?: boolean
  version: number
  submitted_at: string
  member_count: number
  members: Array<{ student_id: number; student_name: string; student_number: string; class_name: string; major?: string }>
}

export interface StudentTeam {
  id: number
  team_no: string
  academic_year: number
  academic_year_name: string
  leader_id: number
  status: TeamStatus
  status_display: string
  active_member_count: number
  max_members: number
  version: number
  is_leader: boolean
  members: TeamMember[]
  applications: TeamApplication[]
  assignment_issue?: {
    team_id: number
    team_no: string
    member_count: number
    status: number
    reason: string
  } | null
}

export interface TeamInvitation {
  id: number
  team: number
  team_no: string
  leader_name: string
  invitee_name: string
  invitee_student_number: string
  member_count: number
  team_version: number
  status: TeamInvitationStatus
  version: number
  created_at: string
  expires_at: string
  responded_at: string | null
  remaining_seconds: number
  is_expired: boolean
}

export interface TeamInvitee {
  student_id: number
  name: string
  student_number: string
  class_name: string
  has_pending_invitation: boolean
  first_round_admission_status?: 'ADMITTED' | 'PENDING' | 'UNSELECTED' | 'UNVERIFIED'
  first_round_teacher_names?: string[]
  eligible_for_invite?: boolean
  invite_disabled_reason?: string | null
}

export interface RoundTwoClassmate {
  student_id: number
  name: string
  student_number: string
  class_name: string
  is_self: boolean
  first_round_admission_status: 'ADMITTED' | 'PENDING' | 'UNSELECTED' | 'UNVERIFIED'
  first_round_teacher_names: string[]
  eligible_for_second_round: boolean
}

export interface TeamPage<T> {
  count: number
  page: number
  page_size: number
  total_pages: number
  results: T[]
}

export interface AdminTeamPage extends TeamPage<StudentTeam> {
  classes: string[]
}

export interface TeamActionLog {
  id: number
  actor_user_id: number
  action: string
  target_student_id: number | null
  detail: Record<string, unknown>
  created_at: string
}

export interface AdminTeamDetail extends StudentTeam {
  invitations: Array<Record<string, unknown>>
  operation_logs: TeamActionLog[]
}

export interface TeamAssignmentOptions {
  team_id: number
  team_no: string
  leader_name: string
  member_count: number
  members: Array<{ student_id: number; name: string; student_number: string; class_name: string }>
  eligible: boolean
  reason: string
  assigned: boolean
  assignment_teacher: string | null
  version: number
  teachers: Array<{ teacher_id: number; teacher_name: string; max_quota: number; remaining_quota: number; eligible: boolean }>
}

export const teamApi = {
  create(academicYearId: number) {
    return requestV2.post<StudentTeam>('teams/', { academic_year_id: academicYearId })
  },
  mine(academicYearId: number) {
    return requestV2.get<StudentTeam | null>(`teams/mine/?academic_year=${academicYearId}`)
  },
  studentHistory(academicYearId: number) {
    return requestV2.get<TeamApplication[]>(`teams/history/?academic_year=${academicYearId}`)
  },
  roundTwoClassmates(academicYearId: number, page = 1, pageSize = 20) {
    const params = new URLSearchParams({ academic_year: String(academicYearId), page: String(page), page_size: String(pageSize) })
    return requestV2.get<TeamPage<RoundTwoClassmate>>(`teams/round-two-classmates/?${params.toString()}`)
  },
  invitees(teamId: number, search = '', page = 1, pageSize = 20) {
    const params = new URLSearchParams({ search, page: String(page), page_size: String(pageSize) })
    return requestV2.get<TeamPage<TeamInvitee>>(`teams/${teamId}/invitees/?${params.toString()}`)
  },
  invite(teamId: number, studentId: number, version: number) {
    return requestV2.post<TeamInvitation>(`teams/${teamId}/invitations/`, { student_id: studentId, version })
  },
  received() {
    return requestV2.get<TeamInvitation[]>('teams/invitations/received/')
  },
  sent() {
    return requestV2.get<TeamInvitation[]>('teams/invitations/sent/')
  },
  respond(invitation: TeamInvitation, accept: boolean) {
    const action = accept ? 'accept' : 'reject'
    return requestV2.post<TeamInvitation>(`teams/invitations/${invitation.id}/${action}/`, {
      version: invitation.version,
      team_version: invitation.team_version,
    })
  },
  revoke(invitation: TeamInvitation) {
    return requestV2.post<TeamInvitation>(`teams/invitations/${invitation.id}/revoke/`, { version: invitation.version })
  },
  leave(team: StudentTeam) {
    return requestV2.post<StudentTeam>(`teams/${team.id}/leave/`, { version: team.version })
  },
  remove(team: StudentTeam, studentId: number) {
    return requestV2.post<StudentTeam>(`teams/${team.id}/members/${studentId}/remove/`, { version: team.version })
  },
  dissolve(team: StudentTeam) {
    return requestV2.post<StudentTeam>(`teams/${team.id}/dissolve/`, { version: team.version })
  },
  submit(team: StudentTeam, teacherId: number, round: 1 | 2) {
    return requestV2.post<TeamApplication>(`teams/${team.id}/applications/`, {
      teacher_id: teacherId,
      round,
      version: team.version,
    })
  },
  cancel(application: TeamApplication) {
    return requestV2.post<TeamApplication>(`teams/applications/${application.id}/cancel/`, { version: application.version })
  },
  teacherApplications(academicYearId: number) {
    return requestV2.get<TeamApplication[]>(`teams/teacher-applications/?academic_year=${academicYearId}`)
  },
  review(application: TeamApplication, approve: boolean) {
    const action = approve ? 'approve' : 'reject'
    return requestV2.post<TeamApplication>(`teams/applications/${application.id}/${action}/`, { version: application.version })
  },
  adminList(params: { academic_year?: number; status?: TeamStatus | ''; class_name?: string; q?: string; page?: number; page_size?: number }) {
    const search = new URLSearchParams()
    if (params.academic_year) search.set('academic_year', String(params.academic_year))
    if (params.status) search.set('status', String(params.status))
    if (params.class_name) search.set('class', params.class_name)
    if (params.q) search.set('q', params.q)
    search.set('page', String(params.page ?? 1))
    search.set('page_size', String(params.page_size ?? 20))
    return requestV2.get<AdminTeamPage>(`teams/admin/teams/?${search.toString()}`)
  },
  adminDetail(teamId: number) {
    return requestV2.get<AdminTeamDetail>(`teams/${teamId}/admin-detail/`)
  },
  teamAssignmentOptions(teamId: number) {
    return requestV2.get<TeamAssignmentOptions>(`teams/${teamId}/assignment-options/`)
  },
  manualAssignTeam(teamId: number, teacherId: number, version: number) {
    return requestV2.post<{ team_id: number; assigned_count: number; admission_ids: number[] }>(`teams/${teamId}/manual-assign/`, { teacher_id: teacherId, version })
  },
}
