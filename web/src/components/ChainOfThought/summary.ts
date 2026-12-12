import { formatDuration, formatSeconds, t } from '../../i18n'
import type { ThinkingStepView, ToolStep } from './types'

export function toolLabel(step: ToolStep, running = false) {
  switch (step.toolName) {
    case 'search_web': return t(running ? 'Tool.Searching' : 'Tool.Search')
    case 'scrape_web': return t(running ? 'Tool.Scraping' : 'Tool.Scrape')
    case 'workspace_read_file': return t(running ? 'Tool.ReadingFile' : 'Tool.ReadFile')
    default: {
      const name = step.title || step.toolName
      return running ? t('Tool.Running', name) : name
    }
  }
}

export function summarize(steps: readonly ThinkingStepView[], loading: boolean) {
  if (loading) {
    const current = steps.at(-1)
    if (!current) return { key: 'waiting', label: t('ChainOfThought.Waiting') }
    if (current.type === 'tool') {
      return { key: 'tool:' + current.toolCallId, label: toolLabel(current, true) }
    }
    const title = current.title || t('ChainOfThought.Thinking')
    return {
      key: 'reasoning:' + current.id + ':' + (current.title ?? ''),
      label: current.durationMs == null ? title : t('ChainOfThought.Timed', title, formatSeconds(current.durationMs)),
    }
  }

  let elapsed = 0
  let calls = 0
  for (const step of steps) {
    elapsed += step.durationMs ?? 0
    if (step.type === 'tool') calls++
  }
  return { key: 'finished', label: t('ChainOfThought.Finished', calls, formatDuration(elapsed)) }
}
