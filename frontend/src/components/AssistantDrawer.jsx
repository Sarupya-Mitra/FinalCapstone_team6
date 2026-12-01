// Finance assistant: a chat drawer available on every page, for every role.
// Answers come from read-only lookups scoped to the signed-in user; each
// answer lists the lookups it used so the user can check the source.
import { Component, useEffect, useRef, useState } from 'react'
import { assistantApi } from '../api/endpoints'
import { useAuth } from '../auth/AuthContext'
import { Button, Spinner } from './ui'

const SUGGESTIONS = {
  clerk: [
    'Which of my invoices still need submitting?',
    'Which of my invoices were rejected?',
    'Do we need a PO for a 12,000 rupee invoice?',
    'What are the payment terms for Bright Office Supplies?',
    'What details must a vendor invoice include?',
    'How much have I submitted per vendor in INR?',
  ],
  approver: [
    'Which high-risk invoices are waiting for my approval?',
    'Why is invoice BRI-301 flagged?',
    'Which pending invoices are over 1,00,000 INR?',
    'Does Bright Office Supplies have open purchase orders?',
    'Who has to approve a large invoice under the policy?',
    'When should a vendor be suspended?',
  ],
  auditor: [
    'Are there open escalations?',
    'How much have we spent per vendor in INR?',
    'Show spend by month this year.',
    'Which high-risk invoices were approved?',
    'Which invoices were rejected?',
    'What does the policy say about matching invoices to POs?',
  ],
  admin: [
    'What is approved but not yet paid?',
    'How much have we spent with Bright Office Supplies?',
    'Show spend by cost center in INR.',
    'Are there open escalations?',
    'When are approved invoices due for payment under the policy?',
    'How many quotations are needed for a purchase?',
  ],
}
const TOOL_LABELS = {
  search_invoices: 'searched invoices',
  get_invoice: 'opened an invoice',
  spend_summary: 'summed spend',
  vendor_overview: 'looked up a vendor',
  my_pending_work: 'checked your queue',
  search_finance_policy: 'searched the policies',
}

// An error inside the drawer must never blank the page it floats over:
// React unmounts the whole tree on an uncaught render/effect error.
class AssistantBoundary extends Component {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  componentDidCatch(error) {
    console.error('Assistant crashed:', error)
  }
  render() {
    if (!this.state.failed) return this.props.children
    return (
      <button
        type="button"
        onClick={() => this.setState({ failed: false })}
        className="fixed bottom-5 right-5 z-40 h-12 px-5 bg-surface-dark text-white text-[14px] font-bold tracking-[0.5px]"
        title="The assistant hit an error. Click to restart it."
      >
        Assistant error · restart
      </button>
    )
  }
}

export default function AssistantDrawer() {
  return (
    <AssistantBoundary>
      <AssistantPanel />
    </AssistantBoundary>
  )
}

function AssistantPanel() {
  const { user } = useAuth()
  const [open, setOpen] = useState(false)
  const [messages, setMessages] = useState([])
  const [conversationId, setConversationId] = useState(null)
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const endRef = useRef(null)

  // Braces matter: newer browsers return a Promise from scrollIntoView, and an
  // effect must return nothing or a cleanup function, or React crashes the tree.
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: 'end' })
  }, [messages, busy])
  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && setOpen(false)
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  if (!user) return null

  const ask = async (text) => {
    const message = (text ?? input).trim()
    if (message.length < 2 || busy) return
    setInput('')
    setMessages((m) => [...m, { from: 'user', text: message }])
    setBusy(true)
    try {
      const res = await assistantApi.chat(message, conversationId)
      setConversationId(res.conversation_id)
      setMessages((m) => [...m, {
        from: 'assistant',
        text: typeof res?.answer === 'string' ? res.answer : 'The assistant returned no answer.',
        lookups: Array.isArray(res?.lookups) ? res.lookups : [],
      }])
    } catch (err) {
      setMessages((m) => [...m, { from: 'assistant', text: String(err?.message || 'The assistant is unavailable.'), error: true }])
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="fixed bottom-5 right-5 z-40 h-12 px-5 bg-surface-dark text-white text-[14px] font-bold tracking-[0.5px] hover:bg-surface-dark-elevated"
        aria-expanded={open}
      >
        {open ? 'Close assistant' : 'Ask the assistant'}
      </button>

      {open && (
        <aside className="fixed bottom-20 right-5 z-40 w-[min(420px,calc(100vw-40px))] h-[min(560px,calc(100vh-120px))] bg-canvas border border-hairline flex flex-col"
          style={{ boxShadow: '0 8px 32px rgba(0,0,0,0.12)' }} aria-label="Finance assistant">
          <div className="px-5 py-4 border-b border-hairline flex items-center justify-between">
            <div>
              <p className="text-title-sm">Finance assistant</p>
              <p className="caption text-muted">Read-only · answers from your data</p>
            </div>
            {messages.length > 0 && (
              <button type="button" className="caption text-muted hover:text-ink" onClick={() => { setMessages([]); setConversationId(null) }}>
                New chat
              </button>
            )}
          </div>

          <div className="flex-1 overflow-y-auto p-5 space-y-4">
            {messages.length === 0 && (
              <div>
                <p className="text-body-sm text-muted mb-3">Ask about invoices, vendors, spend, approvals or policy. For example:</p>
                <div className="flex flex-col gap-2">
                  {(SUGGESTIONS[user.role] || []).map((s) => (
                    <button key={s} type="button" onClick={() => ask(s)}
                      className="text-left text-body-sm px-3 py-2 border border-hairline-strong hover:border-ink">{s}</button>
                  ))}
                </div>
              </div>
            )}
            {messages.map((m, i) => (
              <div key={i} className={m.from === 'user' ? 'flex justify-end' : ''}>
                <div className={`max-w-[90%] px-4 py-3 text-body-sm whitespace-pre-wrap break-words ${
                  m.from === 'user' ? 'bg-surface-dark text-white' : m.error ? 'bg-[#fdf2f2] text-error' : 'bg-surface-soft text-ink'}`}>
                  {m.text}
                  {m.lookups?.length > 0 && (
                    <p className="mt-2 caption text-muted">
                      Sources: {[...new Set(m.lookups.map((l) => TOOL_LABELS[l.tool] || l.tool))].join(', ')}
                    </p>
                  )}
                </div>
              </div>
            ))}
            {busy && <p className="flex items-center gap-2 text-body-sm text-muted"><Spinner className="size-4" /> Looking it up…</p>}
            <div ref={endRef} />
          </div>

          <form className="p-3 border-t border-hairline flex gap-2" onSubmit={(e) => { e.preventDefault(); ask() }}>
            <input className="field field-sm flex-1" value={input} onChange={(e) => setInput(e.target.value)}
              placeholder="Ask a question…" maxLength={1000} aria-label="Question" disabled={busy} />
            <Button type="submit" size="sm" disabled={busy || input.trim().length < 2}>Ask</Button>
          </form>
        </aside>
      )}
    </>
  )
}
