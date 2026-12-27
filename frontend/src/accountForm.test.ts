import { describe, expect, it } from 'vitest'
import { accountDraft } from './accountForm'
import type { Account } from './api'

describe('云游戏赠品默认值', () => {
  it('只给新账号预勾选，每次打开表单都重新初始化', () => {
    const draft = accountDraft()
    expect(draft.redeem_play_card).toBe(true)
    draft.redeem_play_card = false
    expect(accountDraft().redeem_play_card).toBe(true)
  })

  it('编辑时回显已保存选项，不替旧账号开启直领', () => {
    for (const enabled of [true, false, undefined]) {
      const account = { name: '测试', redeem_play_card: enabled } as Account
      expect(accountDraft(account).redeem_play_card).toBe(enabled === true)
    }
  })
})
