import { createSignal } from 'solid-js'

/** 0 关闭，1 保留淡入淡出和原地伸缩，2 允许位移、旋转和缩放。 */
export type AnimationLevel = 0 | 1 | 2

const reducedMotion = typeof matchMedia === 'function'
  ? matchMedia('(prefers-reduced-motion: reduce)')
  : undefined
let preference: AnimationLevel | 'system' = 'system'
const [animationLevel, setCurrentLevel] = createSignal<AnimationLevel>(2)
export { animationLevel }

function applyAnimationLevel() {
  const level = preference === 'system' ? (reducedMotion?.matches ? 1 : 2) : preference
  if (typeof document !== 'undefined' && document.body) {
    const classes = document.body.classList
    classes.toggle('animation-level-0', level === 0)
    classes.toggle('animation-level-1', level >= 1)
    classes.toggle('animation-level-2', level === 2)
  }
  setCurrentLevel(level)
}

/** 默认跟随系统。显式选择的等级保持到再次切回 system。 */
export function setAnimationLevel(value: AnimationLevel | 'system') {
  preference = value
  applyAnimationLevel()
}

if (typeof document !== 'undefined') {
  if (document.body) applyAnimationLevel()
  else document.addEventListener('DOMContentLoaded', applyAnimationLevel, { once: true })
  reducedMotion?.addEventListener('change', applyAnimationLevel)
  import.meta.hot?.dispose(() => {
    document.removeEventListener('DOMContentLoaded', applyAnimationLevel)
    reducedMotion?.removeEventListener('change', applyAnimationLevel)
  })
}
