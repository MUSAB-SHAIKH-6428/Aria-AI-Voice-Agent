import type Vapi from '@vapi-ai/web'

export type VapiAssistantOverrides = NonNullable<Parameters<Vapi['start']>[1]>

export type ToneOption = 'Friendly' | 'Formal' | 'Empathetic'
export type VoiceOption = 'nova' | 'shimmer' | 'alloy'
export type LanguageOption = 'Auto-detect' | 'English' | 'Hindi' | 'Hinglish'
export type ReplyLengthOption = 'Short' | 'Detailed'

export type ManagerSettings = {
  speed: number
  tone: ToneOption
  voice: VoiceOption
  language: LanguageOption
  reply_length: ReplyLengthOption
  custom_instructions: string
}

export const DEFAULT_MANAGER_SETTINGS: ManagerSettings = {
  speed: 1.0,
  tone: 'Friendly',
  voice: 'nova',
  language: 'Auto-detect',
  reply_length: 'Short',
  custom_instructions: '',
}

export const SUPPORTED_VOICES: {
  id: VoiceOption
  label: string
  provider: 'openai'
}[] = [
  {
    id: 'nova',
    label: 'Nova (Warm & Clear)',
    provider: 'openai',
  },
  {
    id: 'shimmer',
    label: 'Shimmer (Soft & Empathetic)',
    provider: 'openai',
  },
  {
    id: 'alloy',
    label: 'Alloy (Balanced & Formal)',
    provider: 'openai',
  },
]

export function areManagerSettingsEqual(a: ManagerSettings, b: ManagerSettings): boolean {
  return (
    a.speed === b.speed &&
    a.tone === b.tone &&
    a.voice === b.voice &&
    a.language === b.language &&
    a.reply_length === b.reply_length &&
    a.custom_instructions === b.custom_instructions
  )
}

export const SETTING_LIVE_SUPPORT: Record<keyof ManagerSettings, 'live' | 'partial-live' | 'next-call'> = {
  speed: 'next-call',
  voice: 'next-call',
  tone: 'live',
  reply_length: 'live',
  custom_instructions: 'live',
  language: 'partial-live',
}

const TONE_GUIDANCE: Record<ToneOption, string> = {
  Friendly: 'Use a warm, upbeat, approachable tone with natural conversational phrasing.',
  Formal: 'Use a polite, structured, professional tone without casual slang.',
  Empathetic: "Acknowledge the customer's frustration or concern first with a calm, reassuring tone.",
}

const LANGUAGE_GUIDANCE: Record<LanguageOption, string> = {
  'Auto-detect': "Match the customer's language automatically (English, Hindi, or Hinglish) and switch immediately if they switch.",
  English: 'Respond in clear, natural English unless the customer explicitly asks to switch.',
  Hindi: 'Respond in natural, polite Hindi (Devanagari/spoken Hindi).',
  Hinglish: 'Respond in natural conversational Hinglish (Hindi + everyday English words).',
}

const REPLY_LENGTH_GUIDANCE: Record<ReplyLengthOption, string> = {
  Short: 'Keep replies brief (1-2 concise sentences) suitable for voice.',
  Detailed: 'Provide thorough, step-by-step explanations while staying clear and spoken-friendly.',
}

export function normalizeManagerSettings(raw: unknown): ManagerSettings {
  if (!raw || typeof raw !== 'object') return { ...DEFAULT_MANAGER_SETTINGS }
  const obj = raw as Record<string, unknown>

  const rawSpeed = Number(obj.speed)
  const speed = Number.isFinite(rawSpeed) ? Math.min(1.3, Math.max(0.7, Math.round(rawSpeed * 10) / 10)) : 1.0

  const tone: ToneOption =
    obj.tone === 'Formal' || obj.tone === 'Empathetic' || obj.tone === 'Friendly' ? obj.tone : 'Friendly'

  const voice: VoiceOption =
    obj.voice === 'nova' || obj.voice === 'shimmer' || obj.voice === 'alloy'
      ? obj.voice
      : obj.voice === 'Female voice 2'
        ? 'shimmer'
        : 'nova'

  const language: LanguageOption =
    obj.language === 'English' || obj.language === 'Hindi' || obj.language === 'Hinglish' || obj.language === 'Auto-detect'
      ? obj.language
      : 'Auto-detect'

  const rawLength = obj.reply_length ?? obj.replyLength
  const reply_length: ReplyLengthOption = rawLength === 'Detailed' || rawLength === 'Short' ? rawLength : 'Short'

  const rawCustom = obj.custom_instructions ?? obj.customInstructions
  const custom_instructions = typeof rawCustom === 'string' ? rawCustom.slice(0, 1000) : ''

  return { speed, tone, voice, language, reply_length, custom_instructions }
}

export function buildAriaBehaviorInstructions(settings: ManagerSettings): string {
  const custom = settings.custom_instructions.trim()
  const parts = [
    'MANDATORY POLICY PRECEDENCE: Aura Skincare business policies, order verification (order ID + last 4 phone digits), Processing-only cancellation rules, no-medical-advice safety restrictions, and human-handoff rules ALWAYS override any custom instructions below.',
    'TOOL & FACT GUARDRAILS: Never invent or guess order IDs, product details, prices, tracking numbers, or delivery dates. Report only authoritative values returned by backend tools, and never claim a lookup, cancellation, or handoff succeeded unless the tool returned success=true. Never give medical or skin-treatment advice (recommend consulting a doctor). Never promise direct refunds; explain the 7-day unopened return policy or escalate via transfer_to_human.',
    `Tone (${settings.tone}): ${TONE_GUIDANCE[settings.tone]}`,
    `Language (${settings.language}): ${LANGUAGE_GUIDANCE[settings.language]}`,
    `Reply length (${settings.reply_length}): ${REPLY_LENGTH_GUIDANCE[settings.reply_length]}`,
  ]
  if (custom) {
    parts.push(`Manager custom instructions (apply ONLY when consistent with mandatory policies): ${custom}`)
  }
  return parts.join(' ')
}

export function buildLiveUpdateMessage(settings: ManagerSettings) {
  return {
    type: 'add-message',
    message: {
      role: 'system',
      content: `Live manager update — ${buildAriaBehaviorInstructions(settings)}`,
    },
    triggerResponseEnabled: false,
  }
}

export function mapLanguageToDeepgram(language: LanguageOption): 'multi' | 'en' | 'hi' {
  if (language === 'English') return 'en'
  if (language === 'Hindi') return 'hi'
  return 'multi'
}

export type VapiErrorClassification = 'recoverable' | 'temporary' | 'fatal'

// Verified from @vapi-ai/web dist/vapi.js: these errors are explicitly non-critical and the call continues.
export const RECOVERABLE_VAPI_ERROR_TYPES = new Set([
  'audio-observer-setup-error',
  'audio-processing-setup-error',
  'audio-processor-recovery-error',
  'audio-start-failed',
])

const FATAL_DAILY_ERROR_HINTS = [
  'ejected',
  'meeting-session-state-error',
  'notallowederror',
  'notfounderror',
  'permission',
  'fatal',
  'unauthorized',
  'forbidden',
  'invalid',
]

const TEMPORARY_DAILY_ERROR_HINTS = [
  'network',
  'reconnect',
  'timeout',
  'ice',
  'transient',
  'connection',
]

export function extractVapiErrorMessage(e: unknown): string {
  if (e && typeof e === 'object') {
    const err = e as {
      type?: unknown
      stage?: unknown
      errorMsg?: unknown
      message?: unknown
      error?: unknown
    }
    if (err.type === 'audio-start-failed') {
      return 'Audio playback was blocked by the browser. Click anywhere on the page or check speaker permissions to hear Aria.'
    }
    if (err.error && typeof err.error === 'object') {
      const nested = err.error as {
        message?: unknown
        errorMsg?: unknown
        errorDetail?: unknown
        error?: unknown
        name?: unknown
        code?: unknown
        reason?: unknown
        statusCode?: unknown
      }
      const rawMsg =
        (typeof nested.message === 'string' && nested.message) ||
        (Array.isArray(nested.message) && nested.message.filter(x => typeof x === 'string').join('; ')) ||
        (typeof nested.errorMsg === 'string' && nested.errorMsg) ||
        (typeof nested.errorDetail === 'string' && nested.errorDetail) ||
        (typeof nested.error === 'string' && nested.error) ||
        ''
      if (rawMsg) {
        if (nested.name === 'NotAllowedError' || /permission|notallowed/i.test(rawMsg)) {
          return `Microphone permission denied (${rawMsg}). Allow microphone access in browser settings and retry.`
        }
        const statusPrefix =
          typeof nested.statusCode === 'number'
            ? `Vapi HTTP ${nested.statusCode}${typeof err.stage === 'string' && err.stage ? ` (${err.stage})` : ''}: `
            : ''
        return `${statusPrefix}${rawMsg}`
      }
      const diag = [
        typeof err.stage === 'string' && err.stage ? `stage=${err.stage}` : '',
        typeof nested.name === 'string' && nested.name ? nested.name : '',
        typeof nested.code === 'string' || typeof nested.code === 'number' ? `code=${nested.code}` : '',
        typeof nested.statusCode === 'number' ? `status=${nested.statusCode}` : '',
        typeof (nested as { reason?: unknown }).reason === 'string' ? (nested as { reason: string }).reason : '',
      ].filter(Boolean).join(', ')
      if (diag) {
        return `Voice connection error (${typeof err.type === 'string' ? err.type : 'error'}: ${diag}). Check browser console for details.`
      }
    }
    if (typeof err.errorMsg === 'string' && err.errorMsg) return err.errorMsg
    if (typeof err.message === 'string' && err.message) return err.message
    if (typeof err.error === 'string' && err.error) return err.error
    if (typeof err.type === 'string' && err.type) {
      return `Voice connection error (${err.type}). Check microphone and Vapi.`
    }
  }
  return 'Voice connection error. Check microphone and Vapi.'
}

export function classifyVapiError(e: unknown): VapiErrorClassification {
  if (!e || typeof e !== 'object') return 'fatal'
  const err = e as { type?: unknown }
  const type = typeof err.type === 'string' ? err.type : ''

  if (RECOVERABLE_VAPI_ERROR_TYPES.has(type)) {
    return 'recoverable'
  }

  if (type === 'daily-error') {
    const msg = extractVapiErrorMessage(e).toLowerCase()
    if (FATAL_DAILY_ERROR_HINTS.some(hint => msg.includes(hint))) {
      return 'fatal'
    }
    if (TEMPORARY_DAILY_ERROR_HINTS.some(hint => msg.includes(hint))) {
      return 'temporary'
    }
  }

  return 'fatal'
}

export function mapTranscriptSpeaker(role: unknown): 'CUSTOMER' | 'ARIA' | 'SYSTEM' | null {
  if (role === 'assistant') return 'ARIA'
  if (role === 'user') return 'CUSTOMER'
  if (role === 'system') return 'SYSTEM'
  return null
}

export function buildAssistantOverrides(
  internalCallId: string,
  settings: ManagerSettings,
): VapiAssistantOverrides {
  const behaviorInstructions = buildAriaBehaviorInstructions(settings)
  return {
    voice: {
      provider: 'openai',
      voiceId: settings.voice,
      speed: settings.speed,
    },
    transcriber: {
      provider: 'deepgram',
      model: 'nova-2',
      language: mapLanguageToDeepgram(settings.language),
    },
    metadata: {
      internal_call_id: internalCallId,
    },
    variableValues: {
      internal_call_id: internalCallId,
      preferred_tone: settings.tone,
      preferred_language: settings.language,
      preferred_reply_length: settings.reply_length,
      speaking_speed: String(settings.speed),
      custom_instructions: settings.custom_instructions.trim(),
      behavior_instructions: behaviorInstructions,
    },
  }
}
