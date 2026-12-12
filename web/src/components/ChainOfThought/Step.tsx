import { Brain, ChevronRight, FileText, Globe, Search, Wrench } from 'lucide-solid'
import { createMemo, createSignal, For, Match, Show, Switch } from 'solid-js'
import { Dynamic } from 'solid-js/web'
import { formatSeconds, t } from '../../i18n'
import { toolLabel } from './summary'
import { Thumbnails } from './Thumbnails'
import type { ChainOfThoughtActions, ThinkingStepView, ToolStep } from './types'

const icons = new Map([
  ['search_web', Search],
  ['scrape_web', Globe],
  ['workspace_read_file', FileText],
])

function toolHint(step: ToolStep) {
  switch (step.toolName) {
    case 'search_web': return step.query
    case 'scrape_web': return step.url
    case 'workspace_read_file': return step.path
  }
}

function Link(props: { url: string; title: string; step: ToolStep; actions?: ChainOfThoughtActions }) {
  return (
    <Show when={/^https?:\/\//i.test(props.url)} fallback={props.title}>
      <a href={props.url} target="_blank" rel="noopener noreferrer" onClick={event => {
        const open = props.actions?.onOpenLink
        if (open) {
          event.preventDefault()
          open(props.url, props.step)
        }
      }}>{props.title}</a>
    </Show>
  )
}

function ToolDetails(props: { step: ToolStep; actions?: ChainOfThoughtActions }) {
  const step = props.step
  return (
    <>
      <Switch fallback={
        <Show when={step.inputRaw}>
          <pre dir="auto">{step.inputRaw}</pre>
        </Show>
      }>
        <Match when={step.toolName === 'search_web' && step.results}>
          <Show when={step.results?.length} fallback={t('Tool.NoResults')}>
            <For each={step.results}>
              {result => (
                <div class="cot-result" dir="auto">
                  <Link url={result.url} title={result.title} step={step} actions={props.actions} />
                  <Show when={result.snippet}><div>{result.snippet}</div></Show>
                </div>
              )}
            </For>
          </Show>
        </Match>
        <Match when={step.toolName === 'scrape_web' && step.url}>
          <Link url={step.url!} title={step.url!} step={step} actions={props.actions} />
        </Match>
        <Match when={step.toolName === 'workspace_read_file' && step.path}>
          <code dir="auto">{step.path}</code>
        </Match>
      </Switch>
      <For each={step.output}>
        {part => <Show when={part.type === 'text' && part} keyed>
          {text => <pre dir="auto">{text.text}</pre>}
        </Show>}
      </For>
      <Show when={step.error}><div class="cot-error">{step.error}</div></Show>
    </>
  )
}

export function Step(props: {
  step: ThinkingStepView
  actions?: ChainOfThoughtActions
  active: boolean
}) {
  // For 按步骤对象复用实例，只有字段会在本实例内更新。
  const step = props.step
  const tool = step.type === 'tool' ? step : undefined
  const [open, setOpen] = createSignal(false)
  const hint = () => tool && toolHint(tool)
  const label = () => tool ? toolLabel(tool) : step.title || t(props.active ? 'ChainOfThought.Thinking' : 'ChainOfThought.Reasoning')
  const hasDetails = createMemo(() => step.type === 'reasoning'
    ? Boolean(step.text)
    : Boolean(step.error || step.inputRaw || step.results || step.path || step.url ||
      step.output?.some(part => part.type === 'text')))

  return (
    <li class="cot-step" data-step-id={step.id} classList={{ 'is-active': props.active }}>
      <button type="button" class="cot-row" aria-expanded={hasDetails() ? open() : undefined}
        disabled={!hasDetails()} onClick={() => setOpen(!open())}>
        <Dynamic component={tool ? icons.get(tool.toolName) ?? Wrench : Brain} size={17} />
        <span class="cot-label" dir="auto">{label()}</span>
        <Show when={hint()}><span class="cot-hint" dir="auto" title={hint()}>{hint()}</span></Show>
        <Show when={tool?.error}><span class="cot-error">{t('Tool.Failed')}</span></Show>
        <span class="cot-meta">
          <Show when={tool?.toolName === 'search_web' && tool.results}
            fallback={step.durationMs != null && formatSeconds(step.durationMs)}>
            {t('Tool.Results', tool?.results?.length ?? 0)}
          </Show>
        </span>
        <Show when={hasDetails()}><ChevronRight class="cot-arrow" size={15} /></Show>
      </button>
      <Show when={open() && hasDetails()}>
        <div class="cot-details">
          {step.type === 'reasoning' ? <div dir="auto">{step.text}</div> : <ToolDetails step={step} actions={props.actions} />}
        </div>
      </Show>
      {tool && <Thumbnails step={tool} actions={props.actions} />}
    </li>
  )
}
