import { describe, expect, it } from 'vitest'
import {
  diffMouseButtons,
  maskAfterDown,
  maskAfterUp,
  releaseMouseButtons,
} from './pointerButtons'

describe('多鼠标键并发位掩码差分', () => {
  it('按住左键拖拽期间点右键旋转能准确产出 right down 与 right up', () => {
    let mask = 0

    // 1. pointerdown: left (button=0, buttons=1)
    let next = maskAfterDown(mask, 0, 1)
    expect(diffMouseButtons(mask, next)).toEqual([{ type: 'down', button: 'left' }])
    mask = next

    // 2. pointermove: dragging with left still held (buttons=1)
    expect(diffMouseButtons(mask, 1)).toEqual([])

    // 3. pointermove: right button pressed mid-drag (buttons=3 -> left|right)
    expect(diffMouseButtons(mask, 3)).toEqual([{ type: 'down', button: 'right' }])
    mask = 3

    // 4. pointermove: right button released while left stays held (buttons=1)
    expect(diffMouseButtons(mask, 1)).toEqual([{ type: 'up', button: 'right' }])
    mask = 1

    // 5. pointermove: second right-click rotate mid-drag
    expect(diffMouseButtons(mask, 3)).toEqual([{ type: 'down', button: 'right' }])
    mask = 3
    expect(diffMouseButtons(mask, 1)).toEqual([{ type: 'up', button: 'right' }])
    mask = 1

    // 6. pointerup: left released (button=0, buttons=0)
    next = maskAfterUp(mask, 0, 0)
    expect(diffMouseButtons(mask, next)).toEqual([{ type: 'up', button: 'left' }])
    mask = next
    expect(mask).toBe(0)
  })

  it('按住左键后先松左键再松右键（交叉释放）与中键并发均正确映射', () => {
    let mask = maskAfterDown(0, 0, 1) // left
    expect(diffMouseButtons(mask, 5)).toEqual([{ type: 'down', button: 'middle' }]) // 1|4
    mask = 5
    expect(diffMouseButtons(mask, 7)).toEqual([{ type: 'down', button: 'right' }]) // 1|2|4
    mask = 7
    // Release left first while middle+right remain down (buttons=6)
    expect(diffMouseButtons(mask, 6)).toEqual([{ type: 'up', button: 'left' }])
    mask = 6
    // Release middle and right together on cancel/release
    expect(releaseMouseButtons(mask)).toEqual([
      { type: 'up', button: 'right' },
      { type: 'up', button: 'middle' },
    ])
  })

  it('兼容合成事件 buttons=0 时仍按 event.button 推导掩码', () => {
    const downMask = maskAfterDown(0, 2, 0) // button=2 -> right
    expect(downMask).toBe(2)
    expect(diffMouseButtons(0, downMask)).toEqual([{ type: 'down', button: 'right' }])
    const upMask = maskAfterUp(downMask, 2, 0)
    expect(upMask).toBe(0)
    expect(diffMouseButtons(downMask, upMask)).toEqual([{ type: 'up', button: 'right' }])
  })
})
