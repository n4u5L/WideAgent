import { createSignal, onCleanup, onMount, type JSX } from 'solid-js'

export function AutoHeight(props: { children: JSX.Element }) {
  let inner!: HTMLDivElement
  const [height, setHeight] = createSignal<number>()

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
    <div class="cot-card" style={{ height: height() == null ? undefined : height() + 'px' }}>
      <div class="cot-inner" ref={inner}>{props.children}</div>
    </div>
  )
}
