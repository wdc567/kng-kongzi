import zhCN from './messages/zh-CN'
import enUS from './messages/en-US'

export type Locale = 'zh-CN' | 'en-US'

const dictionaries = {
  'zh-CN': zhCN,
  'en-US': enUS
} as const

export const DEFAULT_LOCALE: Locale = 'zh-CN'

type TranslationKey = keyof typeof zhCN

export const t = (
  key: TranslationKey,
  params?: Record<string, string | number>,
  locale: Locale = DEFAULT_LOCALE
) => {
  const template = dictionaries[locale][key] ?? dictionaries['zh-CN'][key] ?? key
  if (!params) return template
  return template.replace(/\{(\w+)\}/g, (_, token: string) => String(params[token] ?? `{${token}}`))
}