import { useCallback, useEffect, useRef, useState } from 'react'
import * as VapiModule from '@vapi-ai/web'
import './App.css'
import {
  DEFAULT_MANAGER_SETTINGS,
  type LanguageOption,
  type ManagerSettings,
  type ReplyLengthOption,
  SUPPORTED_VOICES,
  type ToneOption,
  type VoiceOption,
  buildAssistantOverrides,
  buildLiveUpdateMessage,
  classifyVapiError,
  extractVapiErrorMessage,
  mapTranscriptSpeaker,
  normalizeManagerSettings,
} from './vapiHelpers'

type VapiSession = { id?: string; call?: { id?: string } } | null | undefined
type VapiClient = {
  start: (assistantId: string, assistantOverrides?: Record<string, unknown>) => Promise<VapiSession>
  stop: () => Promise<void>
  send: (message: Record<string, unknown>) => void
  on: (event: string, listener: (payload?: unknown) => void) => void
}
type VapiCtor = new (publicKey: string) => VapiClient

const vapiMod = VapiModule as unknown as {
  default?: VapiCtor | { default?: VapiCtor }
  Vapi?: VapiCtor
}
const VapiConstructor: VapiCtor =
  (typeof vapiMod.default === 'function' ? vapiMod.default : vapiMod.default?.default) ??
  vapiMod.Vapi ??
  (VapiModule as unknown as VapiCtor)
const API_URL = (import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000').replace(/\/$/, '')
const PUBLIC_KEY = import.meta.env.VITE_VAPI_PUBLIC_KEY
const ASSISTANT_ID = import.meta.env.VITE_VAPI_ASSISTANT_ID

type Tab = 'dashboard' | 'console' | 'manager'
type Status = 'Idle' | 'Listening' | 'Thinking' | 'Speaking'
type Call = {
  call_id: string; customer_intent?: string | null; order_id?: string | null
  customer_verified: boolean; resolution_status: 'RESOLVED' | 'UNRESOLVED' | 'HANDED_OFF'
  handed_off_to_human: boolean; language?: string | null; customer_sentiment?: string | null
  call_summary?: string | null; started_at: string; ended_at?: string | null
}
type Order = {
  order_id: string; customer_name: string; item: string; order_value: number
  payment_method: string; status: string; courier?: string | null
}
type Message = { message_id: number; speaker: 'CUSTOMER' | 'ARIA' | 'SYSTEM'; message_text: string; timestamp: string; response_time_ms?: number | null }
type Tool = { execution_id: number; tool_name: string; result?: Record<string, unknown> | null; execution_status: 'SUCCESS' | 'FAILED' | 'REJECTED'; executed_at: string }
type Details = { call: Call; transcript: Message[]; tool_executions: Tool[] }
type LiveMessage = {
  id: string
  speaker: 'CUSTOMER' | 'ARIA' | 'SYSTEM'
  text: string
  timestamp: string
  firstAudioMs?: number
  totalMs?: number
}
type CallMetadata = {
  customer_intent: string | null
  order_id: string | null
  customer_verified: boolean
  resolution_status: 'RESOLVED' | 'UNRESOLVED' | 'HANDED_OFF'
  handed_off_to_human: boolean
  language: string | null
  customer_sentiment: string | null
  call_summary: string | null
}
type PendingTranscript = {
  callId: string
  callToken: string | null
  clientMessageId: string
  speaker: 'CUSTOMER' | 'ARIA' | 'SYSTEM'
  messageText: string
  responseTimeMs: number | null
}

const MANAGER_TOKEN_STORAGE_KEY = 'aria-manager-token'

const generateClientMessageId = (): string => {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `msg-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`
}

const readStoredManagerToken = (): string => {
  try {
    return sessionStorage.getItem(MANAGER_TOKEN_STORAGE_KEY) || ''
  } catch {
    return ''
  }
}

const REQUEST_TIMEOUT_MS = 10_000
const TRANSCRIPT_MAX_RETRIES = 2
const RETRY_DELAYS_MS = [300, 800]

const emptyMetadata = (): CallMetadata => ({
  customer_intent: null,
  order_id: null,
  customer_verified: false,
  resolution_status: 'UNRESOLVED',
  handed_off_to_human: false,
  language: null,
  customer_sentiment: null,
  call_summary: null,
})

class ApiError extends Error {
  status?: number
  constructor(message: string, status?: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function api<T>(
  path: string,
  options?: RequestInit & { managerToken?: string; callToken?: string | null },
  timeoutMs = REQUEST_TIMEOUT_MS,
): Promise<T> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), timeoutMs)
  const { managerToken, callToken, ...fetchOptions } = options ?? {}
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(fetchOptions.headers as Record<string, string> | undefined),
  }
  if (managerToken) headers['Authorization'] = `Bearer ${managerToken}`
  if (callToken) headers['X-Aria-Call-Token'] = callToken
  try {
    const res = await fetch(`${API_URL}${path}`, {
      ...fetchOptions,
      signal: fetchOptions.signal ?? controller.signal,
      headers,
    })
    if (!res.ok) {
      const body = await res.json().catch(() => null)
      throw new ApiError(body?.detail || `Request failed (${res.status})`, res.status)
    }
    return await res.json() as T
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') {
      throw new ApiError(`Request timed out after ${Math.round(timeoutMs / 1000)}s.`)
    }
    throw e
  } finally {
    window.clearTimeout(timer)
  }
}

function isRetryableError(e: unknown): boolean {
  if (e instanceof ApiError && e.status !== undefined) {
    return e.status === 408 || e.status === 429 || e.status >= 500
  }
  return true
}

function deriveMetadataFromBackend(details: Details, current: CallMetadata): CallMetadata {
  const call = details.call
  const tools = details.tool_executions || []
  const succeeded = (name: string) => tools.filter(t => t.tool_name === name && t.execution_status === 'SUCCESS')

  const successfulLookups = succeeded('get_order_details')
  const successfulCancels = succeeded('cancel_order')
  const successfulHandoffs = succeeded('transfer_to_human')

  const lookupVerified = successfulLookups.some(t => t.result?.verified === true)
  const cancelVerified = successfulCancels.some(t => t.result?.verified === true || t.result?.success === true)
  const customer_verified = current.customer_verified || call.customer_verified === true || lookupVerified || cancelVerified

  const handed_off_to_human =
    current.handed_off_to_human ||
    call.handed_off_to_human === true ||
    successfulHandoffs.length > 0

  let resolution_status: CallMetadata['resolution_status']
  if (handed_off_to_human || call.resolution_status === 'HANDED_OFF') {
    resolution_status = 'HANDED_OFF'
  } else if (call.resolution_status === 'RESOLVED' || successfulCancels.length > 0) {
    resolution_status = 'RESOLVED'
  } else {
    resolution_status = 'UNRESOLVED'
  }

  const lookupOrder = successfulLookups.at(-1)?.result?.order
  const lookupOrderId = lookupOrder && typeof lookupOrder === 'object' && 'order_id' in lookupOrder ? (lookupOrder as { order_id?: unknown }).order_id : null
  const toolOrderId =
    successfulHandoffs.at(-1)?.result?.order_id ??
    successfulCancels.at(-1)?.result?.order_id ??
    lookupOrderId ??
    null
  const order_id = call.order_id || (typeof toolOrderId === 'string' ? toolOrderId : null) || current.order_id

  const knownBackendIntent = call.customer_intent && call.customer_intent !== 'unknown' ? call.customer_intent : null
  const customer_intent = knownBackendIntent || (successfulCancels.length > 0 ? 'CANCEL_ORDER' : null) || current.customer_intent

  return {
    customer_intent,
    order_id,
    customer_verified,
    resolution_status,
    handed_off_to_human,
    language: call.language ?? current.language,
    customer_sentiment: call.customer_sentiment ?? current.customer_sentiment,
    call_summary: call.call_summary ?? current.call_summary,
  }
}
const dateText = (v?: string | null) => v ? new Date(v).toLocaleString() : '—'
const titleText = (v?: string | null) => v ? v.replaceAll('_', ' ').toLowerCase().replace(/\b\w/g, c => c.toUpperCase()) : '—'
const money = (v: number) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(v)

export default function App() {
  const [tab, setTab] = useState<Tab>('dashboard')
  const [status, setStatus] = useState<Status>('Idle')
  const [active, setActive] = useState(false)
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState(() => (PUBLIC_KEY ? '' : 'Missing VITE_VAPI_PUBLIC_KEY.'))
  const [live, setLive] = useState<LiveMessage[]>([])
  const [startedAt, setStartedAt] = useState<Date | null>(null)
  const [activeCallId, setActiveCallId] = useState<string | null>(null)
  const [activeVapiId, setActiveVapiId] = useState<string | null>(null)
  const [pendingFinalizeId, setPendingFinalizeId] = useState<string | null>(null)
  const [retryingFinalize, setRetryingFinalize] = useState(false)
  const [transcriptFailures, setTranscriptFailures] = useState(0)
  const [orders, setOrders] = useState<Order[]>([])
  const [calls, setCalls] = useState<Call[]>([])
  const [details, setDetails] = useState<Details | null>(null)
  const [loading, setLoading] = useState(true)
  const [selectedLoading, setSelectedLoading] = useState(false)
  const [backend, setBackend] = useState<'Checking' | 'Connected' | 'Offline'>('Checking')
  const [managerToken, setManagerToken] = useState<string>(() => readStoredManagerToken())
  const [tokenInput, setTokenInput] = useState('')
  const [authRequired, setAuthRequired] = useState<boolean>(() => !readStoredManagerToken())
  const [managerSettings, setManagerSettings] = useState<ManagerSettings>(() => {
    try { return normalizeManagerSettings(JSON.parse(localStorage.getItem('aria-manager-settings') || 'null')) }
    catch { return { ...DEFAULT_MANAGER_SETTINGS } }
  })
  const [settingsSaving, setSettingsSaving] = useState(false)
  const [settingsStatus, setSettingsStatus] = useState('')
  const [previewingVoice, setPreviewingVoice] = useState<VoiceOption | null>(null)

  const vapi = useRef<VapiClient | null>(null)
  const internalId = useRef<string | null>(null)
  const callTokenRef = useRef<string | null>(null)
  const managerTokenRef = useRef<string>(managerToken)
  const vapiId = useRef<string | null>(null)
  const activeRef = useRef(false)
  const startingRef = useRef(false)
  const callEndedRef = useRef(false)
  const startupErrorRef = useRef(false)
  const lastStartErrorRef = useRef<string | null>(null)
  const lastStartErrorTypeRef = useRef<string | null>(null)
  const pendingMessages = useRef<PendingTranscript[]>([])
  const drainPromise = useRef<Promise<void> | null>(null)
  const failedTranscripts = useRef<PendingTranscript[]>([])
  const finalPatchStartedRef = useRef(false)
  const finalizePromise = useRef<Promise<void> | null>(null)
  const stopPromise = useRef<Promise<void> | null>(null)
  const lastCustomerAt = useRef<number | null>(null)
  const firstSpeechAt = useRef<number | null>(null)
  const statusRef = useRef<Status>('Idle')
  const finalized = useRef<string | null>(null)
  const finalizing = useRef(false)
  const metadata = useRef<CallMetadata>(emptyMetadata())

  useEffect(() => {
    statusRef.current = status
  }, [status])

  useEffect(() => {
    managerTokenRef.current = managerToken
  }, [managerToken])

  const refresh = useCallback(async (tokenOverride?: string) => {
    const token = tokenOverride ?? managerTokenRef.current
    setLoading(true)
    try {
      const health = await api<{ status: string }>('/health')
      setBackend(health.status === 'healthy' ? 'Connected' : 'Offline')
    } catch (e) {
      setBackend('Offline')
      setError(e instanceof Error ? e.message : 'Could not reach backend.')
      setLoading(false)
      return
    }

    try {
      const saved = await api<ManagerSettings>('/manager-settings')
      const normalized = normalizeManagerSettings(saved)
      setManagerSettings(normalized)
      try { localStorage.setItem('aria-manager-settings', JSON.stringify(normalized)) } catch { /* ignore */ }
    } catch (e) {
      console.warn('Could not load backend manager settings; using cached values.', e)
    }

    if (!token) {
      setAuthRequired(true)
      setLoading(false)
      return
    }

    try {
      const [orderData, callData] = await Promise.all([
        api<{ orders: Order[] }>('/orders', { managerToken: token }),
        api<{ calls: Call[] }>('/calls', { managerToken: token }),
      ])
      setAuthRequired(false)
      setOrders(orderData.orders || [])
      setCalls(callData.calls || [])
    } catch (e) {
      if (e instanceof ApiError && (e.status === 401 || e.status === 503)) {
        setAuthRequired(true)
        setError(e.message)
      } else {
        setError(e instanceof Error ? e.message : 'Could not load dashboard.')
      }
    } finally {
      setLoading(false)
    }
  }, [])

  const applyManagerToken = async (e: React.FormEvent) => {
    e.preventDefault()
    const trimmed = tokenInput.trim()
    if (!trimmed) return
    try {
      sessionStorage.setItem(MANAGER_TOKEN_STORAGE_KEY, trimmed)
    } catch {
      // sessionStorage may be unavailable in restricted contexts
    }
    managerTokenRef.current = trimmed
    setManagerToken(trimmed)
    setTokenInput('')
    setError('')
    await refresh(trimmed)
  }

  const clearManagerToken = () => {
    try {
      sessionStorage.removeItem(MANAGER_TOKEN_STORAGE_KEY)
    } catch {
      // ignore
    }
    managerTokenRef.current = ''
    setManagerToken('')
    setAuthRequired(true)
    setOrders([])
    setCalls([])
    setDetails(null)
  }

  const stopVapiSafely = useCallback(async () => {
    if (stopPromise.current) return stopPromise.current
    const client = vapi.current
    if (!client) return
    stopPromise.current = (async () => {
      try {
        await client.stop()
      } catch (e) {
        console.error('Vapi stop failed', e)
      } finally {
        stopPromise.current = null
      }
    })()
    return stopPromise.current
  }, [])

  const postTranscriptWithRetry = useCallback(async (item: PendingTranscript): Promise<boolean> => {
    for (let attempt = 0; attempt <= TRANSCRIPT_MAX_RETRIES; attempt++) {
      try {
        await api(`/calls/${item.callId}/messages`, {
          method: 'POST',
          callToken: item.callToken,
          managerToken: item.callToken ? undefined : managerTokenRef.current || undefined,
          body: JSON.stringify({
            speaker: item.speaker,
            message_text: item.messageText,
            response_time_ms: item.responseTimeMs,
            client_message_id: item.clientMessageId,
          }),
        })
        return true
      } catch (e) {
        const retryable = isRetryableError(e)
        if (!retryable || attempt === TRANSCRIPT_MAX_RETRIES) {
          console.error('Transcript save failed', { callId: item.callId, attempt: attempt + 1, error: e })
          return false
        }
        await new Promise(resolve => window.setTimeout(resolve, RETRY_DELAYS_MS[attempt] ?? 800))
      }
    }
    return false
  }, [])

  const drainTranscriptQueue = useCallback(async () => {
    while (drainPromise.current) {
      await drainPromise.current
    }
    if (pendingMessages.current.length === 0) return
    const run = (async () => {
      while (pendingMessages.current.length > 0) {
        const next = pendingMessages.current.shift()!
        const ok = await postTranscriptWithRetry(next)
        if (!ok) {
          failedTranscripts.current.push(next)
          setTranscriptFailures(failedTranscripts.current.length)
        }
      }
    })()
    drainPromise.current = run
    try {
      await run
    } finally {
      if (drainPromise.current === run) drainPromise.current = null
    }
  }, [postTranscriptWithRetry])

  const saveMessage = useCallback((speaker: 'CUSTOMER' | 'ARIA' | 'SYSTEM', text: string, responseTime?: number) => {
    const id = internalId.current
    const messageText = text.trim()
    if (!messageText) return
    const item: PendingTranscript = {
      callId: id ?? '',
      callToken: callTokenRef.current,
      clientMessageId: generateClientMessageId(),
      speaker,
      messageText,
      responseTimeMs: responseTime ?? null,
    }
    if (!id || finalPatchStartedRef.current) {
      failedTranscripts.current.push(item)
      setTranscriptFailures(failedTranscripts.current.length)
      console.warn('Transcript arrived without an open writable call record', { speaker, callId: id, finalPatchStarted: finalPatchStartedRef.current })
      return
    }
    pendingMessages.current.push(item)
    void drainTranscriptQueue()
  }, [drainTranscriptQueue])

  const finish = useCallback(async (isRetry = false) => {
    if (finalizePromise.current) return finalizePromise.current
    const id = internalId.current
    if (!id || finalized.current === id || finalizing.current) return

    const run = (async () => {
      finalizing.current = true
      callEndedRef.current = true
      if (isRetry) setRetryingFinalize(true)
      try {
        while (pendingMessages.current.length > 0 || drainPromise.current) {
          await drainTranscriptQueue()
        }

        const authOpts = {
          callToken: callTokenRef.current,
          managerToken: callTokenRef.current ? undefined : managerTokenRef.current || undefined,
        }

        // Pull authoritative call & tool execution state from the backend when available.
        try {
          const latest = await api<Details>(`/calls/${id}`, authOpts)
          metadata.current = deriveMetadataFromBackend(latest, metadata.current)
        } catch (e) {
          console.warn('Could not refresh call metadata before finalization; using safe defaults.', e)
        }

        finalPatchStartedRef.current = true
        await api(`/calls/${id}/end`, { method: 'PATCH', ...authOpts, body: JSON.stringify(metadata.current) })
        finalized.current = id
        internalId.current = null
        callTokenRef.current = null
        vapiId.current = null
        lastCustomerAt.current = null
        firstSpeechAt.current = null
        startupErrorRef.current = false
        lastStartErrorRef.current = null
        setActiveCallId(null)
        setActiveVapiId(null)
        setPendingFinalizeId(null)
        if (failedTranscripts.current.length > 0) {
          setError(`Call finalized, but ${failedTranscripts.current.length} transcript message(s) could not be saved. Open the Manager Control Panel to verify.`)
        }
        await refresh()
      } catch (e) {
        finalPatchStartedRef.current = false
        setPendingFinalizeId(id)
        setError('Call ended, but its record could not be finalized. Click "Retry finalization" or verify in the Manager Control Panel.')
        console.error(e)
      } finally {
        finalizing.current = false
        if (isRetry) setRetryingFinalize(false)
      }
    })()

    finalizePromise.current = run
    return run.finally(() => {
      if (finalizePromise.current === run) finalizePromise.current = null
    })
  }, [drainTranscriptQueue, refresh])

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void refresh()
    }, 0)
    return () => window.clearTimeout(timer)
  }, [refresh])

  useEffect(() => {
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      if (activeRef.current || (internalId.current && finalized.current !== internalId.current)) {
        event.preventDefault()
      }
    }
    const handlePageHide = () => {
      const id = internalId.current
      if (!id || finalized.current === id || finalPatchStartedRef.current) return
      // Best-effort only: browsers do not guarantee async requests complete during unload.
      try {
        const headers: Record<string, string> = { 'Content-Type': 'application/json' }
        if (callTokenRef.current) headers['X-Aria-Call-Token'] = callTokenRef.current
        else if (managerTokenRef.current) headers['Authorization'] = `Bearer ${managerTokenRef.current}`
        void fetch(`${API_URL}/calls/${id}/end`, {
          method: 'PATCH',
          headers,
          body: JSON.stringify(metadata.current),
          keepalive: true,
        })
      } catch {
        // Ignore unload errors.
      }
    }
    window.addEventListener('beforeunload', handleBeforeUnload)
    window.addEventListener('pagehide', handlePageHide)
    return () => {
      window.removeEventListener('beforeunload', handleBeforeUnload)
      window.removeEventListener('pagehide', handlePageHide)
    }
  }, [])

  useEffect(() => {
    if (!PUBLIC_KEY) return
    const client = new VapiConstructor(PUBLIC_KEY)
    vapi.current = client
    client.on('call-start', () => {
      if (callEndedRef.current) return
      activeRef.current = true
      setActive(true)
      setStatus('Listening')
      setStartedAt(prev => prev ?? new Date())
      if (!startupErrorRef.current && !lastStartErrorRef.current) setError('')
    })
    client.on('call-end', () => {
      activeRef.current = false
      callEndedRef.current = true
      lastCustomerAt.current = null
      firstSpeechAt.current = null
      setActive(false)
      setStatus('Idle')
      setStarting(false)
      setStartedAt(null)
      void finish()
    })
    client.on('speech-start', () => {
      if (!activeRef.current || callEndedRef.current) return
      if (lastCustomerAt.current !== null && firstSpeechAt.current === null) {
        firstSpeechAt.current = Date.now()
      }
      setStatus('Speaking')
    })
    client.on('speech-end', () => {
      if (!activeRef.current || callEndedRef.current) return
      setStatus('Listening')
    })
    client.on('call-start-failed', (payload?: unknown) => {
      console.error('[Vapi call-start-failed]', payload)
    })
    client.on('camera-error', (payload?: unknown) => {
      console.warn('[Vapi camera-error]', payload)
    })
    client.on('network-connection', (payload?: unknown) => {
      console.warn('[Vapi network-connection]', payload)
      if (!activeRef.current || callEndedRef.current) return
      const evt = payload as { event?: unknown; type?: unknown } | undefined
      const state = typeof evt?.event === 'string' ? evt.event : typeof evt?.type === 'string' ? evt.type : ''
      if (state === 'interrupted') {
        setError('Network connection interrupted. Attempting to reconnect…')
      } else if (state === 'connected') {
        setError('')
      }
    })
    client.on('message', (payload?: unknown) => {
      const m = payload as { type?: unknown; transcriptType?: unknown; transcript?: unknown; role?: unknown } | undefined
      if (m?.type !== 'transcript') return
      if (m?.transcriptType === 'partial' && m?.role === 'user') {
        if (activeRef.current && !callEndedRef.current && statusRef.current === 'Speaking') {
          firstSpeechAt.current = null
          setStatus('Listening')
        }
        return
      }
      if (m?.transcriptType !== 'final') return
      const text = String(m.transcript || '').trim()
      if (!text) return
      const speaker = mapTranscriptSpeaker(m.role)
      if (!speaker) {
        console.warn('Ignoring transcript message with unexpected role', m.role)
        return
      }
      const now = Date.now()
      let latency: number | undefined
      let firstAudioMs: number | undefined
      if (speaker === 'CUSTOMER') {
        lastCustomerAt.current = now
        firstSpeechAt.current = null
        if (activeRef.current && !callEndedRef.current) setStatus('Thinking')
      } else if (speaker === 'ARIA' && lastCustomerAt.current !== null) {
        latency = now - lastCustomerAt.current
        if (firstSpeechAt.current !== null && firstSpeechAt.current >= lastCustomerAt.current) {
          firstAudioMs = firstSpeechAt.current - lastCustomerAt.current
        }
        lastCustomerAt.current = null
        firstSpeechAt.current = null
        if (activeRef.current && !callEndedRef.current) setStatus('Listening')
      }
      setLive(prev => [
        ...prev,
        {
          id: `${now}-${prev.length}`,
          speaker,
          text,
          timestamp: new Date(now).toISOString(),
          firstAudioMs,
          totalMs: latency,
        },
      ])
      saveMessage(speaker, text, latency)
    })
    client.on('error', (e?: unknown) => {
      const msg = extractVapiErrorMessage(e)
      const classification = classifyVapiError(e)
      if (classification === 'recoverable') {
        console.warn('[Vapi recoverable error]', e)
        setError(`Audio warning: ${msg}`)
        return
      }
      if (classification === 'temporary') {
        console.warn('[Vapi temporary connection error]', e)
        setError(`Connection warning: ${msg}`)
        return
      }
      console.error('[Vapi fatal error]', e)
      lastStartErrorRef.current = msg
      lastStartErrorTypeRef.current =
        e && typeof e === 'object' && 'type' in e && typeof (e as { type?: unknown }).type === 'string'
          ? (e as { type: string }).type
          : null
      setError(msg)
      setStarting(false)
      if (startingRef.current) {
        startupErrorRef.current = true
        setStatus('Idle')
        return
      }
      if (activeRef.current || (internalId.current && finalized.current !== internalId.current)) {
        activeRef.current = false
        callEndedRef.current = true
        lastCustomerAt.current = null
        firstSpeechAt.current = null
        setActive(false)
        setStatus('Idle')
        setStartedAt(null)
        void stopVapiSafely().then(() => finish())
      } else {
        setStatus('Idle')
      }
    })
    return () => {
      try { void client.stop() } catch { /* teardown */ }
      if (internalId.current && finalized.current !== internalId.current) {
        void finish()
      }
      vapi.current = null
    }
  }, [finish, saveMessage, stopVapiSafely])

  const startCall = async () => {
    if (startingRef.current || activeRef.current) return
    if (finalizing.current || (internalId.current && finalized.current !== internalId.current)) {
      setError('A previous call record has not been finalized yet. Click "Retry finalization" before starting a new call.')
      return
    }
    if (!vapi.current || !ASSISTANT_ID) {
      setError('Missing VITE_VAPI_ASSISTANT_ID or Vapi client configuration.')
      return
    }
    startingRef.current = true
    setError('')
    setStarting(true)
    try {
      // Wait for any previous transcript queue drain to settle before resetting state.
      if (drainPromise.current) await drainPromise.current
      if (pendingMessages.current.length > 0) await drainTranscriptQueue()

      setLive([])
      setTranscriptFailures(0)
      setPendingFinalizeId(null)
      setActiveCallId(null)
      setActiveVapiId(null)
      internalId.current = null
      callTokenRef.current = null
      vapiId.current = null
      activeRef.current = false
      callEndedRef.current = false
      startupErrorRef.current = false
      lastStartErrorRef.current = null
      lastStartErrorTypeRef.current = null
      finalized.current = null
      finalizing.current = false
      finalPatchStartedRef.current = false
      failedTranscripts.current = []
      lastCustomerAt.current = null
      firstSpeechAt.current = null
      metadata.current = emptyMetadata()

      const record = await api<{ call_id: string; call_token?: string }>('/calls', {
        method: 'POST',
        managerToken: managerTokenRef.current || undefined,
        body: JSON.stringify({
          vapi_call_id: null,
          voice_settings: {
            speed: managerSettings.speed,
            tone: managerSettings.tone,
            voice: managerSettings.voice,
            language: managerSettings.language,
            reply_length: managerSettings.reply_length,
          },
        }),
      })
      internalId.current = record.call_id
      callTokenRef.current = record.call_token ?? null
      setActiveCallId(record.call_id)

      let session = await vapi.current.start(
        ASSISTANT_ID,
        buildAssistantOverrides(record.call_id, managerSettings),
      )
      if (!session && lastStartErrorTypeRef.current === 'start-method-error') {
        console.warn('[Vapi] Retrying start without assistantOverrides after start-method-error')
        lastStartErrorRef.current = null
        lastStartErrorTypeRef.current = null
        setError('')
        session = await vapi.current.start(ASSISTANT_ID)
      }
      const id = session?.id || session?.call?.id
      if (!id) {
        throw new Error(lastStartErrorRef.current || 'Vapi started but did not return a call ID.')
      }
      vapiId.current = id
      setActiveVapiId(id)

      await api(`/calls/${record.call_id}/vapi-id`, {
        method: 'PATCH',
        callToken: callTokenRef.current,
        managerToken: callTokenRef.current ? undefined : managerTokenRef.current,
        body: JSON.stringify({ vapi_call_id: id }),
      })

      if (!callEndedRef.current) {
        activeRef.current = true
        setActive(true)
        setStatus('Listening')
        setStartedAt(prev => prev ?? new Date())
        setTab('console')
      }
    } catch (e) {
      startupErrorRef.current = true
      callEndedRef.current = true
      activeRef.current = false
      const message = lastStartErrorRef.current || (e instanceof Error ? e.message : 'Could not start call.')
      setError(message)
      setActive(false)
      setStatus('Idle')
      setStartedAt(null)
      await stopVapiSafely()
      await finish()
    } finally {
      startingRef.current = false
      setStarting(false)
    }
  }

  const endCall = async () => {
    activeRef.current = false
    callEndedRef.current = true
    lastCustomerAt.current = null
    setActive(false)
    setStatus('Idle')
    setStarting(false)
    setStartedAt(null)
    await stopVapiSafely()
    await finish()
  }

  const openDetails = async (id: string) => {
    setSelectedLoading(true); setDetails(null)
    try { setDetails(await api<Details>(`/calls/${id}`, { managerToken: managerTokenRef.current })) }
    catch (e) { setError(e instanceof Error ? e.message : 'Could not load call record.') }
    finally { setSelectedLoading(false) }
  }

  const applyLiveUpdateIfActive = (next: ManagerSettings): boolean => {
    if (!activeRef.current || callEndedRef.current || !vapi.current) return false
    try {
      vapi.current.send(buildLiveUpdateMessage(next))
      return true
    } catch (e) {
      console.warn('Could not send live Vapi settings update', e)
      return false
    }
  }

  const saveManagerSettings = async () => {
    if (!managerTokenRef.current) {
      setAuthRequired(true)
      setError('Enter the manager access key above to save settings to the backend.')
      return
    }
    setSettingsSaving(true)
    setSettingsStatus('')
    try {
      const saved = await api<ManagerSettings>('/manager-settings', {
        method: 'PUT',
        managerToken: managerTokenRef.current,
        body: JSON.stringify(managerSettings),
      })
      const normalized = normalizeManagerSettings(saved)
      setManagerSettings(normalized)
      try { localStorage.setItem('aria-manager-settings', JSON.stringify(normalized)) } catch { /* ignore */ }
      const appliedLive = applyLiveUpdateIfActive(normalized)
      setSettingsStatus(
        appliedLive
          ? 'Saved to backend and applied mid-call (tone, reply length, instructions). Speed, voice, and STT language apply from the next call.'
          : 'Settings saved to backend. Speed, voice, tone, language, reply length, and custom instructions will apply on the next call.',
      )
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save manager settings.')
    } finally {
      setSettingsSaving(false)
    }
  }

  const resetManagerSettings = async () => {
    if (!managerTokenRef.current) {
      setAuthRequired(true)
      setError('Enter the manager access key above to reset backend settings.')
      return
    }
    setSettingsSaving(true)
    setSettingsStatus('')
    try {
      const reset = await api<ManagerSettings>('/manager-settings/reset', {
        method: 'POST',
        managerToken: managerTokenRef.current,
      })
      const normalized = normalizeManagerSettings(reset)
      setManagerSettings(normalized)
      try { localStorage.setItem('aria-manager-settings', JSON.stringify(normalized)) } catch { /* ignore */ }
      const appliedLive = applyLiveUpdateIfActive(normalized)
      setSettingsStatus(
        appliedLive
          ? 'Reset to defaults in backend and updated active call guidance.'
          : 'Settings reset to defaults in backend.',
      )
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not reset manager settings.')
    } finally {
      setSettingsSaving(false)
    }
  }

  const previewVoice = (voiceId: VoiceOption) => {
    if (typeof window === 'undefined' || !('speechSynthesis' in window)) {
      setError('Browser speech preview is not supported in this browser.')
      return
    }
    window.speechSynthesis.cancel()
    if (previewingVoice === voiceId) {
      setPreviewingVoice(null)
      return
    }
    const spec = SUPPORTED_VOICES.find(v => v.id === voiceId) ?? SUPPORTED_VOICES[0]
    const utterance = new SpeechSynthesisUtterance(spec.sampleText)
    utterance.rate = managerSettings.speed
    utterance.pitch = spec.pitchHint
    utterance.lang = managerSettings.language === 'Hindi' ? 'hi-IN' : 'en-IN'
    utterance.onend = () => setPreviewingVoice(null)
    utterance.onerror = () => setPreviewingVoice(null)
    setPreviewingVoice(voiceId)
    window.speechSynthesis.speak(utterance)
  }

  const updateManagerSetting = <K extends keyof ManagerSettings>(key: K, value: ManagerSettings[K]) =>
    setManagerSettings(current => ({ ...current, [key]: value }))

  const resolved = calls.filter(c => c.resolution_status === 'RESOLVED').length
  const followups = calls.filter(c => c.resolution_status !== 'RESOLVED' || c.handed_off_to_human).length
  const nav: { id: Tab; label: string; icon: string }[] = [
    { id: 'dashboard', label: "Manager's Dashboard", icon: '◫' }, { id: 'console', label: 'Live Console', icon: '◉' }, { id: 'manager', label: 'Manager Control Panel', icon: '⚙' },
  ]

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand-lockup"><div className="brand-mark">A</div><div><div className="brand-name">aura</div><div className="brand-caption">SKINCARE</div></div></div>
      <div className="workspace-label">WORKSPACE</div>
      <nav className="sidebar-nav">{nav.map(n => <button key={n.id} className={`nav-item ${tab === n.id ? 'active' : ''}`} onClick={() => setTab(n.id)}>
        <span className="nav-icon">{n.icon}</span><span>{n.label}</span>{n.id === 'console' && active && <span className="nav-live-dot" />}
      </button>)}</nav>
      <div className="sidebar-bottom"><div className="agent-mini-card"><div className="agent-avatar">A</div><div className="agent-mini-info"><strong>Aria</strong><span>AI Support Agent</span></div><span className={`status-dot ${active ? 'green' : ''}`} /></div>
        <div className="sidebar-footer"><span className={`status-dot ${backend === 'Connected' ? 'green' : backend === 'Offline' ? 'red' : ''}`} /><span>Backend {backend}</span></div></div>
    </aside>

    <main className="main-area">
      <header className="topbar"><div><div className="topbar-eyebrow">AURA SKINCARE / SUPPORT OPERATIONS</div><h1>{nav.find(n => n.id === tab)?.label}</h1></div>
        <div className="topbar-right"><div className="system-status"><span className={`status-dot ${backend === 'Connected' ? 'green' : backend === 'Offline' ? 'red' : ''}`} /><span>{backend === 'Connected' ? 'All systems operational' : `Backend ${backend.toLowerCase()}`}</span></div><div className="topbar-avatar">M</div></div></header>
      {(error || pendingFinalizeId) && <div className="alert-banner"><span>!</span><p>{error || 'Call ended, but its record still needs finalization.'}</p>{pendingFinalizeId && <button className="alert-action-button" onClick={() => void finish(true)} disabled={retryingFinalize}>{retryingFinalize ? 'Retrying…' : 'Retry finalization'}</button>}{error && <button onClick={() => setError('')} aria-label="Dismiss error">×</button>}</div>}
      {tab !== 'console' && authRequired && <form className="auth-bar" onSubmit={e => void applyManagerToken(e)}>
        <span>Manager access</span>
        <input type="password" value={tokenInput} onChange={e => setTokenInput(e.target.value)} placeholder="Enter backend MANAGER_API_KEY (session only)" autoComplete="off" />
        <button className="secondary-button" type="submit">Unlock</button>
      </form>}
      {tab !== 'console' && !authRequired && managerToken && <div className="auth-session-row"><button className="text-button" onClick={clearManagerToken}>Lock session</button></div>}

      <div className="page-content">
        {tab === 'dashboard' && <>
          <section className="welcome-row"><div><p className="section-kicker">SUPPORT OPERATIONS AT A GLANCE</p><h2>Manager's Dashboard</h2><p className="muted">Monitor Aria's customer conversations and support operations.</p></div>
            <button className="primary-button" onClick={() => setTab('console')}><span>＋</span> Open live console</button></section>
          <section className="metric-grid"><Metric label="Total calls handled" value={calls.length} note="All recorded calls" icon="◷" /><Metric label="Resolution rate" value={`${calls.length ? Math.round(resolved / calls.length * 100) : 0}%`} note={`${resolved} resolved calls`} icon="✓" /><Metric label="Needs follow-up" value={followups} note="Unresolved or handed off" icon="↗" /><Metric label="Orders in system" value={orders.length} note="Available demo orders" icon="▤" /></section>
          <section className="content-grid">
            <div className="panel"><div className="panel-heading"><div><h3>Recent conversations</h3><p>Latest customer interactions with Aria</p></div><button className="text-button" onClick={() => setTab('manager')}>Manage call records →</button></div>
              {calls.length ? <div className="recent-list">{calls.slice(0, 5).map(c => <button className="recent-call" key={c.call_id} onClick={() => { setTab('manager'); void openDetails(c.call_id) }}>
                <div className="recent-call-icon">◉</div><div className="recent-call-main"><strong>{c.order_id || 'General enquiry'}</strong><span>{titleText(c.customer_intent)} · {dateText(c.started_at)}</span></div><Pill status={c.resolution_status} /><span className="row-chevron">›</span>
              </button>)}</div> : <Empty title="No calls recorded yet" text="Start a test call with Aria. Completed conversations will appear here." />}</div>
            <div className="panel"><div className="panel-heading"><div><h3>Agent status</h3><p>Your AI customer support operator</p></div><span className="agent-live-label"><span className="status-dot green" /> READY</span></div>
              <div className="agent-profile"><div className="agent-large-avatar">A</div><div><h2>Meet Aria</h2><p>Customer Support Assistant</p><span className="language-tag">English · Hindi · Hinglish</span></div></div>
              <div className="agent-info-row"><span>Voice provider</span><strong>Vapi</strong></div><div className="agent-info-row"><span>Backend</span><strong>{backend}</strong></div><div className="agent-info-row"><span>Demo orders</span><strong>{orders.length}</strong></div>
              <button className="primary-button full-button" onClick={() => setTab('console')}>Go to live console →</button></div>
          </section>
          <section className="panel"><div className="panel-heading"><div><h3>Demo orders</h3><p>Sample orders available to Aria during testing</p></div><button className="secondary-button" onClick={() => void refresh()}>↻ Refresh</button></div>
            {loading ? <Loading /> : orders.length ? <div className="table-wrap"><table><thead><tr><th>Order</th><th>Customer</th><th>Item</th><th>Value</th><th>Payment</th><th>Status</th></tr></thead><tbody>{orders.map(o => <tr key={o.order_id}><td><strong className="order-id">{o.order_id}</strong></td><td>{o.customer_name}</td><td>{o.item}</td><td>{money(o.order_value)}</td><td>{o.payment_method}</td><td><OrderStatus status={o.status} /></td></tr>)}</tbody></table></div> : <Empty title="No orders found" text="Check the backend and seeded demo orders." />}</section>
        </>}

        {tab === 'console' && <section className="console-layout">
          <div className="panel live-console-panel"><div className="panel-heading"><div><p className="section-kicker">REAL-TIME CUSTOMER SUPPORT</p><h3>Aria Live Console</h3><p>Start a conversation and monitor the interaction.</p></div><span className={`call-state ${active ? 'active' : ''}`}><span className="status-dot" /> {status}</span></div>
            <div className={`voice-stage ${active ? 'voice-stage-active' : ''}`}><div className="voice-orb"><div className="orb-inner">A</div></div><h2>{active ? 'Aria is with you' : 'Meet Aria.'}</h2><p>{active ? 'Your customer support conversation is live.' : 'Your AI-powered Aura Skincare support assistant.'}</p>
              <div className="voice-stage-meta"><span>● English</span><span>● Hindi</span><span>● Hinglish</span></div>
              {!active ? <button className="primary-button call-button" onClick={startCall} disabled={starting}>{starting ? 'Connecting…' : 'Start Call'}</button> : <button className="end-call-button" onClick={endCall}>End Call</button>}
              {startedAt && <span className="call-started-note">Started {startedAt.toLocaleTimeString()}</span>}</div>
            <div className="transcript-header"><div><h3>Live transcript</h3><p>Conversation messages appear here as Aria and the customer speak.</p></div><span className="transcript-count">{live.length} messages</span></div>
            <div className="transcript-feed">{live.length ? live.map(m => <div className={`transcript-message ${m.speaker.toLowerCase()}`} key={m.id}><div className="message-meta"><strong>{m.speaker === 'ARIA' ? 'Aria' : m.speaker === 'SYSTEM' ? 'System' : 'Customer'}</strong><span>{new Date(m.timestamp).toLocaleTimeString()}</span></div><p>{m.text}</p>{(m.firstAudioMs != null || m.totalMs != null) && <small>{m.firstAudioMs != null ? `First audio: ${m.firstAudioMs} ms` : ''}{m.firstAudioMs != null && m.totalMs != null ? ' · ' : ''}{m.totalMs != null ? `Response: ${m.totalMs} ms` : ''}</small>}</div>) : <Empty title="Waiting for conversation" text="Start a call to see the live transcript." />}</div>
          </div>
          <aside className="console-side"><div className="panel"><div className="panel-heading"><div><h3>Session details</h3><p>Current call information</p></div></div>
            <div className="detail-row"><span>Call status</span><strong>{status}</strong></div><div className="detail-row"><span>Call reference</span><strong>{activeVapiId ? `${activeVapiId.slice(0, 12)}…` : 'Not started'}</strong></div><div className="detail-row"><span>Database record</span><strong>{pendingFinalizeId ? 'Needs finalization' : activeCallId ? 'Created' : 'Pending'}</strong></div><div className="detail-row"><span>Unsaved transcripts</span><strong>{transcriptFailures}</strong></div><div className="detail-row"><span>Backend</span><strong>{backend}</strong></div></div>
            <div className="panel guidance-panel"><h3>Testing checklist</h3><ul><li>Look up a sample order with ID and phone digits.</li><li>Try incorrect verification digits.</li><li>Cancel a Processing order.</li><li>Try cancelling a shipped order.</li><li>Report a damaged product to test handoff.</li><li>Switch between English and Hindi.</li><li>Test the silence check-in and polite ending.</li></ul></div></aside>
        </section>}

        {tab === 'manager' && <>
          <section className="panel"><div className="panel-heading"><div><p className="section-kicker">AGENT CONFIGURATION</p><h3>Aria voice and response controls</h3><p>Settings persist in PostgreSQL and load automatically after refresh. Tone, reply length, and custom instructions can update mid-call; speed, voice, and STT language apply from the next call.</p></div><span className="language-tag">Manager only</span></div>
            <div className="call-summary-grid">
              <label className="detail-tile"><span>Speaking speed · {Number(managerSettings.speed).toFixed(1)}×</span><input type="range" min="0.7" max="1.3" step="0.1" value={managerSettings.speed} onChange={e => updateManagerSetting('speed', Number(e.target.value))} /><small>Applies from next call (OpenAI TTS speed)</small></label>
              <label className="detail-tile"><span>Tone</span><select value={managerSettings.tone} onChange={e => updateManagerSetting('tone', e.target.value as ToneOption)}><option value="Friendly">Friendly</option><option value="Formal">Formal</option><option value="Empathetic">Empathetic</option></select><small>Applies mid-call &amp; next call</small></label>
              <div className="detail-tile"><span>Voice (OpenAI via Vapi)</span><select value={managerSettings.voice} onChange={e => updateManagerSetting('voice', e.target.value as VoiceOption)}>{SUPPORTED_VOICES.map(v => <option key={v.id} value={v.id}>{v.label}</option>)}</select><div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', marginTop: '6px' }}>{SUPPORTED_VOICES.map(v => <button key={v.id} type="button" className="secondary-button" onClick={() => previewVoice(v.id)}>{previewingVoice === v.id ? `Stop ${v.id}` : `Preview ${v.id}`}</button>)}</div><small>Applies from next call · Preview uses browser TTS at selected speed</small></div>
              <label className="detail-tile"><span>Language</span><select value={managerSettings.language} onChange={e => updateManagerSetting('language', e.target.value as LanguageOption)}><option value="Auto-detect">Auto-detect</option><option value="English">English</option><option value="Hindi">Hindi</option><option value="Hinglish">Hinglish</option></select><small>Response style mid-call; STT language from next call</small></label>
              <label className="detail-tile"><span>Reply length</span><select value={managerSettings.reply_length} onChange={e => updateManagerSetting('reply_length', e.target.value as ReplyLengthOption)}><option value="Short">Short</option><option value="Detailed">Detailed</option></select><small>Applies mid-call &amp; next call</small></label>
            </div>
            <div className="panel-heading"><div><h3>Custom instructions</h3><p>Applies mid-call &amp; next call. Example: Tell customers about this week's offer, 10% off orders above ₹999.</p></div></div>
            <textarea className="manager-instructions" rows={4} value={managerSettings.custom_instructions} onChange={e => updateManagerSetting('custom_instructions', e.target.value)} placeholder="Add manager instructions for Aria…" />
            <div className="panel-heading"><p className="muted">Mandatory policy precedence: Aura Skincare business policies, verification, cancellation, safety, and handoff rules always override custom instructions.</p><div><button className="secondary-button" onClick={() => void resetManagerSettings()} disabled={settingsSaving}>Reset defaults</button> <button className="primary-button" onClick={() => void saveManagerSettings()} disabled={settingsSaving}>{settingsSaving ? 'Saving…' : 'Save manager settings'}</button></div></div>{settingsStatus && <p className="success-note">{settingsStatus}</p>}
          </section>
          <section className="panel"><div className="panel-heading"><div><h3>Brand policies and guardrails</h3><p>These rules are fixed and cannot be overridden by custom instructions.</p></div></div><div className="call-summary-grid">
            <Tile label="Shipping" value="Free over ₹499; otherwise ₹50. Delivery 3–5 business days." /><Tile label="Returns" value="Within 7 days; unopened, unused and original packaging." /><Tile label="Damaged items" value="Report within 48 hours with photos for replacement." /><Tile label="Cancellation" value="Processing only. Shipped / Out for Delivery cannot be cancelled." /><Tile label="COD" value="Maximum ₹2,500; cash or UPI at the door." /><Tile label="Skin and health" value="No medical advice. Recommend consulting a doctor." />
          </div></section>
          <section className="history-layout">
          <div className="panel history-list-panel"><div className="panel-heading"><div><h3>Call records and inspection</h3><p>{calls.length} recorded conversations</p></div><button className="secondary-button" onClick={() => void refresh()}>↻ Refresh</button></div>
            {loading ? <Loading /> : calls.length ? calls.map(c => <button key={c.call_id} className={`history-item ${details?.call.call_id === c.call_id ? 'selected' : ''}`} onClick={() => void openDetails(c.call_id)}>
              <div className="history-item-top"><strong>{c.order_id || 'General enquiry'}</strong><Pill status={c.resolution_status} /></div><span>{titleText(c.customer_intent)}</span><small>{dateText(c.started_at)}</small><small className="history-id">{c.call_id}</small>
            </button>) : <Empty title="No call history yet" text="Your recorded calls will appear here." />}</div>
          <div className="panel call-detail-panel">{selectedLoading ? <Loading label="Loading call details…" /> : details ? <>
            <div className="panel-heading"><div><p className="section-kicker">CALL RECORD</p><h3>Conversation details</h3><p>{details.call.call_id}</p></div><Pill status={details.call.resolution_status} /></div>
            <div className="call-summary-grid"><Tile label="Intent" value={titleText(details.call.customer_intent)} /><Tile label="Order" value={details.call.order_id || '—'} /><Tile label="Verified" value={details.call.customer_verified ? 'Yes' : 'No'} /><Tile label="Language" value={details.call.language || '—'} /><Tile label="Sentiment" value={titleText(details.call.customer_sentiment)} /><Tile label="Human handoff" value={details.call.handed_off_to_human ? 'Yes' : 'No'} /></div>
            {details.call.call_summary && <div className="summary-box"><strong>Call summary</strong><p>{details.call.call_summary}</p></div>}
            <h4 className="subsection-title">Transcript</h4><div className="saved-transcript">{details.transcript.length ? details.transcript.map(m => <div className="saved-message" key={m.message_id}><div><strong>{titleText(m.speaker)}</strong><span>{dateText(m.timestamp)}</span></div><p>{m.message_text}</p>{m.response_time_ms != null && <small>Response: {m.response_time_ms} ms</small>}</div>) : <Empty title="No saved transcript" text="No transcript messages were saved for this call." />}</div>
            <h4 className="subsection-title">Tool executions</h4>{details.tool_executions.length ? <div className="tool-list">{details.tool_executions.map(t => <div className="tool-row" key={t.execution_id}><div className="tool-row-main"><strong>{titleText(t.tool_name)}</strong><span>{dateText(t.executed_at)}</span></div><span className={`tool-result ${t.execution_status.toLowerCase()}`}>{t.execution_status}</span></div>)}</div> : <Empty title="No tool executions recorded" text="Order lookup, cancellation and handoff activity will appear here." />}
          </> : <Empty title="Select a conversation" text="Choose a call to inspect its transcript, structured record and tool activity." />}</div>
          </section>
        </>}
      </div>
      <footer className="main-footer"><span>AURA SKINCARE</span><span>ARIA SUPPORT OPERATIONS · DEMO ENVIRONMENT</span></footer>
    </main>
  </div>
}

function Metric({ label, value, note, icon }: { label: string; value: string | number; note: string; icon: string }) {
  return <div className="metric-card"><div className="metric-top"><span>{label}</span><span className="metric-icon">{icon}</span></div><strong className="metric-value">{value}</strong><span className="metric-note">{note}</span></div>
}
function Pill({ status }: { status: string }) {
  const kind = status === 'RESOLVED' ? 'success' : status === 'HANDED_OFF' ? 'info' : 'warning'
  return <span className={`status-pill ${kind}`}>{titleText(status)}</span>
}
function OrderStatus({ status }: { status: string }) {
  const s = status.toLowerCase().replaceAll(' ', '')
  const kind = s === 'delivered' || s === 'cancelled' ? s : s === 'outfordelivery' || s === 'shipped' ? 'shipping' : 'processing'
  return <span className={`order-status ${kind}`}>{status}</span>
}
function Empty({ title, text }: { title: string; text: string }) { return <div className="empty-state"><div className="empty-icon">◌</div><strong>{title}</strong><p>{text}</p></div> }
function Loading({ label = 'Loading data…' }: { label?: string }) { return <div className="loading-state"><span className="loader" />{label}</div> }
function Tile({ label, value }: { label: string; value: string }) { return <div className="detail-tile"><span>{label}</span><strong>{value}</strong></div> }
