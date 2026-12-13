import { ElMessageBox } from 'element-plus'
import { useAdminStore } from '@/stores/admin'

/** 管理员重置账号密码；新密码只在本次输入中传输，不写入前端状态或日志。 */
export function useAdminPasswordReset() {
  const adminStore = useAdminStore()

  return async function resetPassword(userId: number, accountName: string) {
    try {
      const { value } = await ElMessageBox.prompt(
        `请输入「${accountName}」的新密码（至少 8 位）。请通过学校认可的渠道告知账号本人。`,
        '管理员重置密码',
        {
          inputType: 'password',
          inputValidator: (value: string) =>
            value.trim().length >= 8 || '密码长度至少 8 位',
          inputErrorMessage: '密码长度至少 8 位',
          confirmButtonText: '重置密码',
          cancelButtonText: '取消',
        },
      )
      await adminStore.resetAccountPassword(userId, value)
      alert('密码已重置，请通过学校认可的渠道告知账号本人')
    } catch (error) {
      if (error === 'cancel' || error === 'close') return
      alert(error instanceof Error ? error.message : '密码重置失败')
    }
  }
}
