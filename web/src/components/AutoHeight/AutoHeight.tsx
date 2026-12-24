import { createMemo, createSignal, onCleanup, onMount, type JSX, type Ref } from 'solid-js'
import '../../helpers/animationLevel'
import styles from './autoHeight.module.scss'


export const AutoHeight = (props: {
  ref?: Ref<HTMLDivElement>
  children: JSX.Element
  overflowHidden?: boolean
  outerClass?: string
  hasTransition?: boolean
}) => {
  let contentRef!: HTMLDivElement
  const [height, setHeight] = createSignal<number>()
  const hasTransition = createMemo(() => height() != null && props.hasTransition !== false)

  onMount(() => {
    const observer = new ResizeObserver(() => {
      if (!contentRef.getClientRects().length) return
      setHeight(contentRef.offsetHeight)
    })
    observer.observe(contentRef)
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
      <div ref={contentRef}>{props.children}</div>
    </div>
  )
}
