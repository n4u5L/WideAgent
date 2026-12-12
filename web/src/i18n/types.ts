import type { zhCN } from './locales/zh-CN'

export type MessageKey = keyof typeof zhCN

// 从基准语言包按编号推导参数，译文可以自由调整占位符顺序。
type Args<S extends string, A extends (number | string)[] = []> =
  S extends `${string}%${[...A, unknown]['length']}$d${string}` ? Args<S, [...A, number]> :
  S extends `${string}%${[...A, unknown]['length']}$s${string}` ? Args<S, [...A, string]> : A

export type MessageArgs<K extends MessageKey> = Args<(typeof zhCN)[K]>
export type PluralForms = Partial<Record<Intl.LDMLPluralRule, string>> & { other: string }
export type LanguagePack = {
  [K in MessageKey]: MessageArgs<K> extends [number, ...unknown[]] ? string | PluralForms : string
}
