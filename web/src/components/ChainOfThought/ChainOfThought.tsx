import { ChevronDown, ChevronRight } from 'lucide-solid'
import { createEffect, createMemo, createSignal, For, onCleanup, Show, untrack, type JSX } from 'solid-js'
import { animationLevel } from '../../helpers/animationLevel'
import { t } from '../../i18n'
import { AutoHeight } from '../AutoHeight'
import { Step } from './Step'
import { summarize } from './summary'
import type { ChainOfThoughtProps } from './types'
import './chain.scss'

// 等待当前元素自己的动效，关闭动效时直接完成。反向切换时取消旧回调。
function afterAnimations(element: HTMLElement, done: () => void) {
  const animations = element.getAnimations()
  if (!animations.length) return done()
  let cancelled = false
  onCleanup(() => { cancelled = true })
  Promise.allSettled(animations.map(animation => animation.finished)).then(() => {
    if (!cancelled) done()
  })
}

function Summary(props: { value: ReturnType<typeof summarize> }) {
  let previousLayer!: HTMLSpanElement
  const [outgoing, setOutgoing] = createSignal<{ label: string }>()
  createEffect((previous: typeof props.value | undefined) => {
    const next = props.value
    if (previous && previous.key !== next.key) setOutgoing(previous)
    return next
  })
  createEffect(() => {
    if (outgoing()) afterAnimations(previousLayer, () => setOutgoing(undefined))
  })

  return (
    <span class="cot-summary" data-label={props.value.label}>
      <Show when={outgoing()} keyed>
        {old => (
          <span ref={previousLayer} class="cot-out" aria-hidden="true">
            {old.label}
          </span>
        )}
      </Show>
      <Show when={props.value.key} keyed>
        {key => <span class="cot-in" data-phase-key={key}>{props.value.label}</span>}
      </Show>
    </span>
  )
}

// 只测量折叠窗口。以仍在窗口中的第一行作参照，让新旧步骤一起上移。
function slideWindow(list: HTMLOListElement, enabled: () => boolean) {
  let previous = new Map<Element, number>()
  createEffect(() => {
    if (!enabled() || animationLevel() < 2) {
      previous.clear()
      return
    }
    const top = list.parentElement!.getBoundingClientRect().top
    const positions = new Map(Array.from(list.children, row => [
      row, row.getBoundingClientRect().top - top,
    ] as const))
    const first = list.firstElementChild
    if (first && previous.has(first)) {
      const delta = previous.get(first)! - positions.get(first)!
      if (delta > 0) {
        const animation = list.animate(
          [{ transform: 'translateY(' + delta + 'px)' }, { transform: 'translateY(0)' }],
          { duration: 200, easing: 'ease-out' },
        )
        onCleanup(() => animation.cancel())
      }
    }
    previous = positions
  })
}

function Collapsible(props: { open: boolean; children: JSX.Element }) {
  let panel!: HTMLDivElement
  const [mounted, setMounted] = createSignal(untrack(() => props.open))

  createEffect(() => {
    if (props.open) {
      setMounted(true)
      return
    }
    afterAnimations(panel, () => setMounted(false))
  })

  return (
    <div ref={panel} class="cot-panel" classList={{ 'is-open': props.open }} inert={!props.open}>
      <div><Show when={mounted()}>{props.children}</Show></div>
    </div>
  )
}

export function ChainOfThought(props: ChainOfThoughtProps) {
  const [choice, setChoice] = createSignal<boolean>()
  const expanded = () => choice() ?? props.defaultExpanded ?? false
  const toggle = () => {
    const next = !expanded()
    setChoice(next)
    props.actions?.onToggle?.(props.groupId, next)
  }

  const isCard = () => props.style !== 'text'
  const limit = () => Math.max(0, Math.floor(props.previewLimit ?? 2))
  const hidden = () => Math.max(0, props.steps.length - limit())
  const visibleSteps = createMemo(() =>
    isCard() && !expanded() && hidden() ? props.steps.slice(hidden()) : props.steps
  )
  const summary = createMemo(() => summarize(props.steps, props.isLoading))

  const list = () => (
    <ol class="cot-list" ref={el => slideWindow(el, () =>
      isCard() && !expanded() && visibleSteps().length > 0
    )}>
      <For each={visibleSteps()}>
        {step => (
          <Step step={step} actions={props.actions}
            active={props.isLoading && props.steps.at(-1) === step} />
        )}
      </For>
    </ol>
  )

  return (
    <Show when={props.steps.length || props.isLoading}>
      <section class="cot" data-group-id={props.groupId}
        aria-label={t('ChainOfThought.Label')}>
        <Show when={isCard()} fallback={
          <>
            <button type="button" class="cot-header" disabled={!props.steps.length}
              aria-expanded={expanded()} onClick={toggle}>
              <Summary value={summary()} />
              <Show when={props.steps.length}>
                <ChevronRight size={16} />
              </Show>
            </button>
            <Collapsible open={expanded()}>
              {list()}
            </Collapsible>
          </>
        }>
          <div class="cot-card">
            <AutoHeight overflowHidden>
              <Show when={hidden() > 0}>
                <button type="button" class="cot-toggle" aria-expanded={expanded()} onClick={toggle}>
                  <ChevronDown size={17} />
                  {expanded() ? t('ChainOfThought.Collapse') : t('ChainOfThought.Expand', props.steps.length)}
                </button>
              </Show>
              <Show when={props.steps.length} fallback={<div class="cot-wait">{t('ChainOfThought.Waiting')}</div>}>
                {list()}
              </Show>
            </AutoHeight>
          </div>
        </Show>
      </section>
    </Show>
  )
}
