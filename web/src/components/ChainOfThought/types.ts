interface StepBase {
  id: string
  title?: string
  /** 本步累计毫秒数，由数据源更新。 */
  durationMs?: number
}

export interface ReasoningStep extends StepBase {
  type: 'reasoning'
  text: string
}

export interface SearchResult {
  title: string
  url: string
  snippet?: string
}

export interface ImageOutput {
  type: 'image'
  src: string
  alt: string
}

export interface ToolStep extends StepBase {
  type: 'tool'
  toolCallId: string
  toolName: string
  inputRaw?: string
  /** 由上游提取，流式参数无需逐帧解析 JSON。 */
  query?: string
  url?: string
  path?: string
  results?: readonly SearchResult[]
  output?: readonly ({ type: 'text'; text: string } | ImageOutput)[]
  error?: string
}

export type ThinkingStepView = ReasoningStep | ToolStep
export type CotStyle = 'card' | 'text'

export interface ChainOfThoughtActions {
  onToggle?: (groupId: string, expanded: boolean) => void
  onOpenLink?: (url: string, step: ToolStep) => void
  onOpenImage?: (image: ImageOutput, step: ToolStep) => void
}

export interface ChainOfThoughtProps {
  groupId: string
  steps: readonly ThinkingStepView[]
  isLoading: boolean
  style?: CotStyle
  previewLimit?: number
  defaultExpanded?: boolean
  actions?: ChainOfThoughtActions
}
