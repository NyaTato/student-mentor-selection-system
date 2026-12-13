/**
 * 认证 API — 登录、登出、刷新、当前用户、修改密码
 *
 * JWT 登录/登出/刷新/当前用户通过 V2 auth 路由，后端复用 canonical auth service。
 *
 * 学生账号由管理员统一管理；学生不能自行修改或重置密码。
 */
import { requestV2 } from './http'
import { mapUserRole } from './enum-mapper'
import { UserRole, type UserInfo } from '@/types'

/* 后端登录响应 */
interface LoginResponse {
  access: string
  refresh: string
  user: {
    id: number
    username: string
    role: number
    role_display: string
    status: number
    status_display: string
  }
}

/* 后端当前用户响应 */
interface UserProfileResponse {
  id: number
  username: string
  role: number
  role_display: string
  status: number
  status_display: string
  date_joined: string
  is_active: boolean
  student_profile: {
    student_number: string
    name: string
    major: string
    class_name: string
  } | null
  teacher_profile: {
    teacher_number: string
    name: string
    college: string
    title: string
    research_area: string
  } | null
  admin_profile: {
    name: string
  } | null
}

/* 登录 */
export async function loginApi(username: string, password: string): Promise<{
  access: string
  refresh: string
  user: UserInfo
}> {
  const data = await requestV2.post<LoginResponse>('auth/login/', { username, password })
  const role = mapUserRole(data.user.role)
  /* 根据 role 和 profile 推导显示名 */
  let name = data.user.username
  if (role === UserRole.ADMIN && data.user.role_display) {
    name = data.user.role_display === '管理员' ? '系统管理员' : data.user.username
  }
  return {
    access: data.access,
    refresh: data.refresh,
    user: {
      id: data.user.id,
      username: data.user.username,
      name,
      role,
    },
  }
}

/* 登出 */
export async function logoutApi(refresh: string): Promise<void> {
  await requestV2.post('auth/logout/', { refresh })
}

/* 获取当前用户完整信息 */
export async function getMeApi(): Promise<UserProfileResponse> {
  return requestV2.get<UserProfileResponse>('auth/me/')
}

/* 修改密码 — v2 接口：PUT /api/v2/users/{user_id}/change_password */
export async function changePasswordApi(
  userId: number,
  oldPassword: string,
  newPassword: string,
): Promise<void> {
  await requestV2.put(`users/${userId}/change_password`, {
    old_password: oldPassword,
    new_password: newPassword,
  })
}
