import { useCallback, useEffect, useRef, useState } from 'react'
import * as VapiModule from '@vapi-ai/web'
import './App.css'

const VapiConstructor: any = (VapiModule as any).default?.default ?? (VapiModule as any).default ?? (VapiModule as any).Vapi ?? VapiModule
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
type Tool = { execution_id: number; tool_name: string; execution_status: 'SUCCESS' | 'FAILED' | 'REJECTED'; executed_at: string }
type Details = { call: Call; transcript: Message[]; tool_executions: Tool[] }
type LiveMessage = { id: string; speaker: 'CUSTOMER' | 'ARIA'; text: string; timestamp: string }

async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, { ...options, headers: { 'Content-Type': 'application/json', ...options?.headers } })
  if (!res.ok) { const body = await res.json().catch(() => null); throw new Error(body?.detail || `Request failed (${res.status})`) }
  return res.json() as Promise<T>
}
const dateText = (v?: string | null) => v ? new Date(v).toLocaleString() : '—'
const titleText = (v?: string | null) => v ? v.replaceAll('_', ' ').toLowerCase().replace(/\b\w/g, c => c.toUpperCase()) : '—'
const money = (v: number) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(v)

export default function App() {
  const [tab, setTab] = useState<Tab>('dashboard')
  const [status, setStatus] = useState<Status>('Idle')
  const [active, setActive] = useState(false)
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState('')
  const [live, setLive] = useState<LiveMessage[]>([])
  const [startedAt, setStartedAt] = useState<Date | null>(null)
  const [orders, setOrders] = useState<Order[]>([])
  const [calls, setCalls] = useState<Call[]>([])
  const [details, setDetails] = useState<Details | null>(null)
  const [loading, setLoading] = useState(true)
  const [selectedLoading, setSelectedLoading] = useState(false)
  const [backend, setBackend] = useState<'Checking' | 'Connected' | 'Offline'>('Checking')
  const [managerSettings, setManagerSettings] = useState(() => {
    try { return JSON.parse(localStorage.getItem('aria-manager-settings') || 'null') || { speed: 1, tone: 'Friendly', voice: 'Female voice 1', language: 'Auto-detect', replyLength: 'Short', customInstructions: '' } }
    catch { return { speed: 1, tone: 'Friendly', voice: 'Female voice 1', language: 'Auto-detect', replyLength: 'Short', customInstructions: '' } }
  })
  const [settingsSaved, setSettingsSaved] = useState(false)

  const vapi = useRef<any>(null)
  const internalId = useRef<string | null>(null)
  const vapiId = useRef<string | null>(null)
  const queue = useRef<Promise<void>>(Promise.resolve())
  const lastCustomerAt = useRef<number | null>(null)
  const finalized = useRef<string | null>(null)
  const finalizing = useRef(false)
  const metadata = useRef({
    customer_intent: null as string | null, order_id: null as string | null, customer_verified: false,
    resolution_status: 'UNRESOLVED' as 'RESOLVED' | 'UNRESOLVED' | 'HANDED_OFF',
    handed_off_to_human: false, language: null as string | null, customer_sentiment: null as string | null,
    call_summary: null as string | null,
  })

  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      const [health, orderData, callData] = await Promise.all([
        api<{ status: string }>('/health'),
        api<{ orders: Order[] }>('/orders'),
        api<{ calls: Call[] }>('/calls'),
      ])
      setBackend(health.status === 'healthy' ? 'Connected' : 'Offline')
      setOrders(orderData.orders || [])
      setCalls(callData.calls || [])
    } catch (e) { setBackend('Offline'); setError(e instanceof Error ? e.message : 'Could not load dashboard.') }
    finally { setLoading(false) }
  }, [])

  const saveMessage = useCallback((speaker: 'CUSTOMER' | 'ARIA', text: string, responseTime?: number) => {
    const id = internalId.current
    if (!id || !text.trim()) return
    queue.current = queue.current.then(() => api(`/calls/${id}/messages`, {
      method: 'POST', body: JSON.stringify({ speaker, message_text: text.trim(), response_time_ms: responseTime ?? null }),
    })).then(() => undefined).catch(e => console.error('Transcript save failed', e))
  }, [])

  const finish = useCallback(async () => {
    const id = internalId.current
    if (!id || finalized.current === id || finalizing.current) return
    finalizing.current = true
    try {
      await queue.current
      await api(`/calls/${id}/end`, { method: 'PATCH', body: JSON.stringify(metadata.current) })
      finalized.current = id
      internalId.current = null
      vapiId.current = null
      await refresh()
    } catch (e) { setError('Call ended, but its record could not be finalized. open the Manager Control Panel to verify.'); console.error(e) }
    finally { finalizing.current = false }
  }, [refresh])

  useEffect(() => { void refresh() }, [refresh])

  useEffect(() => {
    if (!PUBLIC_KEY) { setError('Missing VITE_VAPI_PUBLIC_KEY.'); return }
    const client = new VapiConstructor(PUBLIC_KEY)
    vapi.current = client
    client.on('call-start', () => { setActive(true); setStatus('Listening'); setStartedAt(new Date()); setError('') })
    client.on('call-end', () => { setActive(false); setStatus('Idle'); setStarting(false); setStartedAt(null); void finish() })
    client.on('speech-start', () => setStatus('Speaking'))
    client.on('speech-end', () => setStatus('Listening'))
    client.on('message', (m: any) => {
      if (m?.type !== 'transcript' || m?.transcriptType !== 'final') return
      const text = String(m.transcript || '').trim()
      if (!text) return
      const speaker = m.role === 'assistant' ? 'ARIA' : 'CUSTOMER'
      const now = Date.now()
      let latency: number | undefined
      if (speaker === 'CUSTOMER') { lastCustomerAt.current = now; setStatus('Thinking') }
      else if (lastCustomerAt.current !== null) { latency = now - lastCustomerAt.current; lastCustomerAt.current = null; setStatus('Listening') }
      setLive(prev => [...prev, { id: `${now}-${prev.length}`, speaker, text, timestamp: new Date(now).toISOString() }])
      saveMessage(speaker, text, latency)
    })
    client.on('error', (e: any) => { setError(e?.error?.message || e?.message || 'Voice connection error. Check microphone and Vapi.'); setStarting(false); setStatus('Idle') })
    return () => { try { client.stop() } catch { /* teardown */ }; vapi.current = null }
  }, [finish, saveMessage])

  const startCall = async () => {
    if (!vapi.current || !ASSISTANT_ID) { setError('Missing VITE_VAPI_ASSISTANT_ID or Vapi client configuration.'); return }
    setError(''); setLive([]); setStarting(true); internalId.current = null; vapiId.current = null
    finalized.current = null; finalizing.current = false; queue.current = Promise.resolve(); lastCustomerAt.current = null
    metadata.current = { customer_intent: null, order_id: null, customer_verified: false, resolution_status: 'UNRESOLVED', handed_off_to_human: false, language: null, customer_sentiment: null, call_summary: null }
    try {
      const record = await api<{ call_id: string }>('/calls', { method: 'POST', body: JSON.stringify({ vapi_call_id: null, voice_settings: { speed: managerSettings.speed, tone: managerSettings.tone, voice: managerSettings.voice, language: managerSettings.language, reply_length: managerSettings.replyLength } }) })
      internalId.current = record.call_id
      const session: any = await vapi.current.start(ASSISTANT_ID)
      const id = session?.id || session?.call?.id
      if (!id) throw new Error('Vapi started but did not return a call ID.')
      vapiId.current = id
      await api(`/calls/${record.call_id}/vapi-id`, { method: 'PATCH', body: JSON.stringify({ vapi_call_id: id }) })
      setActive(true); setStatus('Listening'); setStartedAt(new Date()); setTab('console')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start call.')
      try { vapi.current?.stop() } catch { /* stop */ }
      await finish()
    } finally { setStarting(false) }
  }

  const endCall = async () => {
    try { vapi.current?.stop(); await new Promise(r => setTimeout(r, 250)); await finish() }
    catch (e) { setError(e instanceof Error ? e.message : 'Could not end call.') }
    setActive(false); setStatus('Idle'); setStartedAt(null)
  }

  const openDetails = async (id: string) => {
    setSelectedLoading(true); setDetails(null)
    try { setDetails(await api<Details>(`/calls/${id}`)) }
    catch (e) { setError(e instanceof Error ? e.message : 'Could not load call record.') }
    finally { setSelectedLoading(false) }
  }

  const saveManagerSettings = () => {
    localStorage.setItem('aria-manager-settings', JSON.stringify(managerSettings))
    setSettingsSaved(true)
    window.setTimeout(() => setSettingsSaved(false), 2500)
  }
  const updateManagerSetting = (key: string, value: string | number) => setManagerSettings((current: any) => ({ ...current, [key]: value }))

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
      {error && <div className="alert-banner"><span>!</span><p>{error}</p><button onClick={() => setError('')} aria-label="Dismiss error">×</button></div>}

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
            <div className="transcript-feed">{live.length ? live.map(m => <div className={`transcript-message ${m.speaker.toLowerCase()}`} key={m.id}><div className="message-meta"><strong>{m.speaker === 'ARIA' ? 'Aria' : 'Customer'}</strong><span>{new Date(m.timestamp).toLocaleTimeString()}</span></div><p>{m.text}</p></div>) : <Empty title="Waiting for conversation" text="Start a call to see the live transcript." />}</div>
          </div>
          <aside className="console-side"><div className="panel"><div className="panel-heading"><div><h3>Session details</h3><p>Current call information</p></div></div>
            <div className="detail-row"><span>Call status</span><strong>{status}</strong></div><div className="detail-row"><span>Call reference</span><strong>{vapiId.current ? `${vapiId.current.slice(0, 12)}…` : 'Not started'}</strong></div><div className="detail-row"><span>Database record</span><strong>{internalId.current ? 'Created' : 'Pending'}</strong></div><div className="detail-row"><span>Backend</span><strong>{backend}</strong></div></div>
            <div className="panel guidance-panel"><h3>Testing checklist</h3><ul><li>Look up a sample order with ID and phone digits.</li><li>Try incorrect verification digits.</li><li>Cancel a Processing order.</li><li>Try cancelling a shipped order.</li><li>Report a damaged product to test handoff.</li><li>Switch between English and Hindi.</li><li>Test the silence check-in and polite ending.</li></ul></div></aside>
        </section>}

        {tab === 'manager' && <>
          <section className="panel"><div className="panel-heading"><div><p className="section-kicker">AGENT CONFIGURATION</p><h3>Aria voice and response controls</h3><p>Manager preferences are saved in this browser. These controls are a UI foundation; live Vapi voice overrides and shared server-side settings still need integration.</p></div><span className="language-tag">Manager only</span></div>
            <div className="call-summary-grid">
              <label className="detail-tile"><span>Speaking speed · {Number(managerSettings.speed).toFixed(1)}×</span><input type="range" min="0.7" max="1.3" step="0.1" value={managerSettings.speed} onChange={e => updateManagerSetting('speed', Number(e.target.value))} /></label>
              <label className="detail-tile"><span>Tone</span><select value={managerSettings.tone} onChange={e => updateManagerSetting('tone', e.target.value)}><option>Friendly</option><option>Formal</option><option>Empathetic</option></select></label>
              <label className="detail-tile"><span>Voice</span><select value={managerSettings.voice} onChange={e => updateManagerSetting('voice', e.target.value)}><option>Female voice 1</option><option>Female voice 2</option></select><small>Confirm available Vapi voice IDs before enabling voice switching or preview.</small></label>
              <label className="detail-tile"><span>Language</span><select value={managerSettings.language} onChange={e => updateManagerSetting('language', e.target.value)}><option>Auto-detect</option><option>English</option><option>Hindi</option><option>Hinglish</option></select></label>
              <label className="detail-tile"><span>Reply length</span><select value={managerSettings.replyLength} onChange={e => updateManagerSetting('replyLength', e.target.value)}><option>Short</option><option>Detailed</option></select></label>
            </div>
            <div className="panel-heading"><div><h3>Custom instructions</h3><p>For example: Tell customers about this week's offer, 10% off orders above ₹999.</p></div></div>
            <textarea className="manager-instructions" rows={4} value={managerSettings.customInstructions} onChange={e => updateManagerSetting('customInstructions', e.target.value)} placeholder="Add manager instructions for Aria…" />
            <div className="panel-heading"><p className="muted">Brand policies always take priority over custom instructions. Settings currently persist in this browser only.</p><div><button className="secondary-button" onClick={() => { const defaults = { speed: 1, tone: 'Friendly', voice: 'Female voice 1', language: 'Auto-detect', replyLength: 'Short', customInstructions: '' }; setManagerSettings(defaults); localStorage.setItem('aria-manager-settings', JSON.stringify(defaults)); setSettingsSaved(true) }}>Reset defaults</button> <button className="primary-button" onClick={saveManagerSettings}>Save manager settings</button></div></div>{settingsSaved && <p className="success-note">Settings saved in this browser.</p>}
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
