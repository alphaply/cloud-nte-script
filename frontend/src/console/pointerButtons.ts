export type MouseButton = 'left' | 'middle' | 'right'

// W3C MouseEvent/PointerEvent `buttons` bitmask: 1=left, 2=right, 4=middle.
// Note that `event.button` uses 0=left, 1=middle, 2=right.
export const BUTTON_MASKS: ReadonlyArray<readonly [number, MouseButton]> = [
  [1, 'left'],
  [2, 'right'],
  [4, 'middle'],
]

export const INDEX_TO_BUTTON: readonly MouseButton[] = ['left', 'middle', 'right']

export const BUTTON_TO_MASK: Record<MouseButton, number> = {
  left: 1,
  right: 2,
  middle: 4,
}

export type ButtonTransition = { type: 'down' | 'up'; button: MouseButton }

/**
 * Diff previously tracked mouse buttons against the current W3C `event.buttons`
 * bitmask (1=left, 2=right, 4=middle).
 *
 * Per the Pointer Events spec, pressing or releasing a secondary button while
 * another button is already held dispatches `pointermove` with an updated
 * `buttons` bitmask instead of `pointerdown`/`pointerup`.
 */
export function diffMouseButtons(prevMask: number, nextMask: number): ButtonTransition[] {
  const prev = prevMask & 7
  const next = nextMask & 7
  const changes: ButtonTransition[] = []
  for (const [bit, button] of BUTTON_MASKS) {
    const wasDown = (prev & bit) !== 0
    const isDown = (next & bit) !== 0
    if (!wasDown && isDown) changes.push({ type: 'down', button })
    else if (wasDown && !isDown) changes.push({ type: 'up', button })
  }
  return changes
}

export function maskAfterDown(prevMask: number, buttonIndex: number, buttonsMask: number): number {
  const btn = INDEX_TO_BUTTON[buttonIndex]
  const known = buttonsMask & 7
  if (!btn) return known
  return known ? (known | BUTTON_TO_MASK[btn]) : ((prevMask & 7) | BUTTON_TO_MASK[btn])
}

export function maskAfterUp(prevMask: number, buttonIndex: number, buttonsMask: number): number {
  const btn = INDEX_TO_BUTTON[buttonIndex]
  const known = buttonsMask & 7
  if (!btn) return known
  return (known ? known : (prevMask & 7)) & ~BUTTON_TO_MASK[btn]
}

export function releaseMouseButtons(prevMask: number): ButtonTransition[] {
  return diffMouseButtons(prevMask, 0)
}
