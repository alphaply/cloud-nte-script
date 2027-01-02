import type { DialogApi, MessageApi } from 'naive-ui'
import { api, type Account, type AccountDeletion } from './api'

export function confirmAccountDeletion(
  { id, name }: Pick<Account, 'id' | 'name'>,
  dialog: Pick<DialogApi, 'warning'>,
  message: Pick<MessageApi, 'error' | 'warning' | 'success'>,
  onDeleted: (id: string) => Promise<void>,
) {
  function setSubmitting(loading: boolean) {
    prompt.loading = loading
    prompt.closable = prompt.closeOnEsc = !loading
    prompt.negativeButtonProps = { disabled: loading }
  }
  // Keep the name and ID stable through polling and the dialog's leave transition.
  const prompt = dialog.warning({
    title: '删除账号',
    content: `确定删除「${name}」吗？这会清除本地配置、登录状态、排班和运行记录，分享链接也会失效。此操作无法撤销，不影响游戏内数据。`,
    negativeText: '取消',
    positiveText: '确认删除',
    positiveButtonProps: { type: 'error' },
    maskClosable: false,
    onPositiveClick: async () => {
      if (prompt.loading) return false
      setSubmitting(true)
      let result: AccountDeletion
      try {
        result = await api<AccountDeletion>(`/accounts/${id}`, 'DELETE')
      } catch (error) {
        setSubmitting(false)
        message.error((error as Error).message)
        return false
      }
      if (result.warning) message.warning(result.warning)
      else message.success(`已删除「${name}」`)
      try {
        await onDeleted(id)
      } catch {
        message.warning('账号已删除，列表刷新失败，请刷新页面。')
      }
    },
  })
}
