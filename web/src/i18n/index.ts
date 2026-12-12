import { createSignal } from 'solid-js'
import { zhCN } from './locales/zh-CN'
import { en } from './locales/en'
import { ar } from './locales/ar'
import type { LanguagePack, MessageArgs, MessageKey } from './types'

export type { LanguagePack, MessageArgs, MessageKey } from './types'

export const languages = {
  'zh-CN': { name: '简体中文', dir: 'ltr', messages: zhCN },
  en: { name: 'English', dir: 'ltr', messages: en },
  ar: { name: 'العربية', dir: 'rtl', messages: ar },
} as const
export type Locale = keyof typeof languages
const supported = Object.keys(languages) as Locale[]
const fallback: Locale = 'zh-CN'
const storageKey = 'wideharness.locale'
const [locale, selectLocale] = createSignal<Locale>(fallback)
export { locale }

export function resolveLocale(preferences: readonly string[]): Locale {
  for (const tag of preferences) {
    try {
      const { baseName, language } = new Intl.Locale(tag.replaceAll('_', '-'))
      const match = supported.find(code => code === baseName)
        ?? supported.find(code => code.split('-')[0] === language)
      if (match) return match
    } catch {
      // 跳过无效的系统语言或过期设置。
    }
  }
  return fallback
}

function applyLocale(code: Locale) {
  if (typeof document !== 'undefined') {
    document.documentElement.lang = code
    document.documentElement.dir = languages[code].dir
  }
  selectLocale(code)
}

/** 宿主在挂载前初始化。指定语言优先于已保存的偏好和浏览器语言。 */
export function initI18n(preferred?: string) {
  let saved: string | null = null
  try { saved = localStorage.getItem(storageKey) } catch { /* 存储不可用 */ }
  const system = typeof navigator === 'undefined' ? [] : navigator.languages
  applyLocale(resolveLocale([preferred, saved, ...system].filter((tag): tag is string => !!tag)))
}

export function setLocale(tag: string) {
  const code = resolveLocale([tag])
  applyLocale(code)
  try { localStorage.setItem(storageKey, code) } catch { /* 仅在本次会话生效 */ }
}

// 流式计时每秒会多次更新，按语言复用 Intl 实例。
const formats = new Map<Locale, ReturnType<typeof makeFormats>>()
function makeFormats(code: Locale) {
  return {
    integer: new Intl.NumberFormat(code),
    tenths: new Intl.NumberFormat(code, { minimumFractionDigits: 1, maximumFractionDigits: 1 }),
    plurals: new Intl.PluralRules(code),
  }
}

function formatters() {
  const code = locale()
  let result = formats.get(code)
  if (!result) formats.set(code, result = makeFormats(code))
  return result
}

/** 纯文本插值。第一个数字参数决定复数形式，参数内容不会被二次解析。 */
export function t<K extends MessageKey>(key: K, ...args: MessageArgs<K>): string {
  const pack: LanguagePack = languages[locale()].messages
  const message = pack[key] ?? zhCN[key]
  const template = typeof message === 'string' ? message
    : message[formatters().plurals.select(Number(args[0]))] ?? message.other
  if (!args.length) return template
  return template.replace(/%(\d+)\$([ds])/g, (_, index, type) => {
    const value = args[Number(index) - 1]
    return type === 'd' ? formatters().integer.format(Number(value)) : String(value)
  })
}

export function formatSeconds(ms: number) {
  return t('Duration.LiveSeconds', formatters().tenths.format(ms / 1000))
}

export function formatDuration(ms: number) {
  const total = Math.round(ms / 1000)
  const days = Math.floor(total / 86400)
  const hours = Math.floor(total / 3600) % 24
  const minutes = Math.floor(total / 60) % 60
  const seconds = total % 60
  const parts = []
  if (days) parts.push(t('Duration.Days', days))
  if (hours) parts.push(t('Duration.Hours', hours))
  if (minutes) parts.push(t('Duration.Minutes', minutes))
  if (seconds || !parts.length) parts.push(t('Duration.Seconds', seconds))
  return parts.join(t('Duration.Separator'))
}
