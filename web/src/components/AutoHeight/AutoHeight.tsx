import { createMemo, createSignal, onCleanup, onMount, type JSX, type Ref } from 'solid-js'
import '../../helpers/animationLevel'
import styles from './autoHeight.module.scss'

export interface AutoHeightProps {
  ref?: Ref<HTMLDivElement>
  children: JSX.Element
  overflowHidden?: boolean
  outerClass?: string
  hasTransition?: boolean
}

export function AutoHeight(props: AutoHeightProps) {
  let inner!: HTMLDivElement
  const [height, setHeight] = createSignal<number>()
  // 首次测量前和禁用过渡时由内容自然撑开。高度为 0 也是有效测量。
  const hasTransition = createMemo(() => height() != null && props.hasTransition !== false)

  onMount(() => {
    const observer = new ResizeObserver(() => {
      // 切到隐藏的面板时保留上次高度。
      if (!inner.getClientRects().length) return
      setHeight(inner.offsetHeight)
    })
    observer.observe(inner)
    onCleanup(() => observer.disconnect())
  })

  return (
    <div
      ref={props.ref}
      class={[
        styles.outer, props.outerClass,
        props.overflowHidden && styles.overflowHidden,
        hasTransition() && styles.hasTransition,
      ].filter(Boolean).join(' ')}
      style={{ height: hasTransition() ? height() + 'px' : undefined }}
    >
      <div ref={inner}>{props.children}</div>
    </div>
  )
}
