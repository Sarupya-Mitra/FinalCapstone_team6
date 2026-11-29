import { useState } from 'react'
import { adminApi } from '../../api/endpoints'
import { useAuth } from '../../auth/AuthContext'
import { Alert, Button, Container, EmptyState, ErrorState, Field, FilterChips, Hero, Loading, Modal, Section, StatusBadge, Table, TextLink } from '../../components/ui'
import { formatDate } from '../../lib/format'
import { useAsync } from '../../lib/useAsync'

const ROLES = ['clerk', 'approver', 'auditor', 'admin']
const PASSWORD_HINT = 'At least 10 characters with upper case, lower case and a digit.'

export default function UsersPage() {
  const { user: me } = useAuth()
  const [role, setRole] = useState(null)
  const users = useAsync(() => adminApi.users(), [])
  const [modal, setModal] = useState(null) // {type:'new'} | {type:'reset', user}
  const [flash, setFlash] = useState(null)
  const [error, setError] = useState(null)

  const rows = (users.data || []).filter((u) => !role || u.role === role)
  const toggle = async (u) => {
    setError(null)
    try {
      const saved = await adminApi.updateUser(u.role, u.id, { is_active: !u.is_active })
      users.setData((list) => list.map((x) => (x.role === u.role && x.id === u.id ? saved : x)))
      setFlash(`${saved.name} is now ${saved.is_active ? 'active' : 'deactivated (signed out immediately)'}.`)
    } catch (ex) {
      setError(ex.message)
    }
  }

  return (
    <>
      <Hero eyebrow="Admin" title="Users" actions={<Button onClick={() => setModal({ type: 'new' })}>Add user</Button>}>
        Everyone who can sign in. Deactivating a user signs them out at once. Every change is in the audit log.
      </Hero>
      <Container>
        <Section>
          {flash && <Alert tone="success" className="mb-4" onClose={() => setFlash(null)}>{flash}</Alert>}
          {error && <Alert tone="error" className="mb-4" onClose={() => setError(null)}>{error}</Alert>}
          <div className="mb-4">
            <FilterChips value={role} onChange={setRole}
              options={[{ value: null, label: `All (${users.data?.length ?? 0})` },
                ...ROLES.map((r) => ({ value: r, label: `${r[0].toUpperCase()}${r.slice(1)}s (${(users.data || []).filter((u) => u.role === r).length})` }))]} />
          </div>
          {users.loading && !users.data ? <Loading /> : users.error ? <ErrorState error={users.error} onRetry={users.reload} /> : (
            <Table rows={rows} rowKey={(u) => `${u.role}:${u.id}`} empty={<EmptyState title="No users" />}
              columns={[
                { key: 'name', header: 'Name', render: (u) => <span className="font-bold">{u.name}</span> },
                { key: 'email', header: 'Email' },
                { key: 'role', header: 'Role', render: (u) => <span className="capitalize">{u.role}</span> },
                { key: 'is_active', header: 'Status', render: (u) => <StatusBadge status={u.is_active ? 'active' : 'inactive'} /> },
                { key: 'created_at', header: 'Since', render: (u) => formatDate(u.created_at) },
                { key: 'actions', header: '', align: 'right', render: (u) => {
                  const self = u.role === me?.role && u.id === me?.id
                  return (
                    <div className="flex justify-end gap-4">
                      <TextLink onClick={() => setModal({ type: 'reset', user: u })}>Reset password</TextLink>
                      {!self && <TextLink className={u.is_active ? '!text-error' : ''} onClick={() => toggle(u)}>{u.is_active ? 'Deactivate' : 'Activate'}</TextLink>}
                    </div>
                  )
                } },
              ]} />
          )}
        </Section>
      </Container>
      {modal?.type === 'new' && (
        <NewUserModal onClose={() => setModal(null)} onSaved={(u) => { setModal(null); users.setData((l) => [...(l || []), u]); setFlash(`${u.name} added as ${u.role}.`) }} />
      )}
      {modal?.type === 'reset' && (
        <ResetModal user={modal.user} onClose={() => setModal(null)} onSaved={() => { setFlash(`Password reset for ${modal.user.name}.`); setModal(null) }} />
      )}
    </>
  )
}

function NewUserModal({ onClose, onSaved }) {
  const [form, setForm] = useState({ role: 'clerk', name: '', email: '', password: '' })
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)
  const set = (k) => (e) => setForm((s) => ({ ...s, [k]: e.target.value }))
  const submit = async (e) => {
    e.preventDefault()
    setSaving(true); setError(null)
    try { onSaved(await adminApi.createUser(form)) } catch (ex) { setError(ex.message) } finally { setSaving(false) }
  }
  return (
    <Modal open title="Add user" onClose={onClose}
      footer={<><Button variant="secondary" onClick={onClose} disabled={saving}>Cancel</Button><Button type="submit" form="user-form" loading={saving}>Add user</Button></>}>
      <form id="user-form" onSubmit={submit} className="space-y-4" noValidate>
        {error && <Alert tone="error">{error}</Alert>}
        <Field label="Role" htmlFor="u-role">
          <select id="u-role" className="field" value={form.role} onChange={set('role')}>
            {ROLES.map((r) => <option key={r} value={r}>{r[0].toUpperCase() + r.slice(1)}</option>)}
          </select>
        </Field>
        <Field label="Name" htmlFor="u-name"><input id="u-name" className="field" value={form.name} onChange={set('name')} maxLength={100} autoFocus /></Field>
        <Field label="Email" htmlFor="u-email"><input id="u-email" type="email" className="field" value={form.email} onChange={set('email')} /></Field>
        <Field label="Initial password" hint={PASSWORD_HINT} htmlFor="u-pw"><input id="u-pw" type="password" className="field" value={form.password} onChange={set('password')} autoComplete="new-password" /></Field>
      </form>
    </Modal>
  )
}

function ResetModal({ user, onClose, onSaved }) {
  const [password, setPassword] = useState('')
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)
  const submit = async (e) => {
    e.preventDefault()
    setSaving(true); setError(null)
    try { await adminApi.resetPassword(user.role, user.id, password); onSaved() } catch (ex) { setError(ex.message) } finally { setSaving(false) }
  }
  return (
    <Modal open title={`Reset password: ${user.name}`} onClose={onClose}
      footer={<><Button variant="secondary" onClick={onClose} disabled={saving}>Cancel</Button><Button type="submit" form="reset-form" loading={saving}>Reset password</Button></>}>
      <form id="reset-form" onSubmit={submit} className="space-y-4" noValidate>
        {error && <Alert tone="error">{error}</Alert>}
        <Field label="New password" hint={PASSWORD_HINT} htmlFor="r-pw">
          <input id="r-pw" type="password" className="field" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" autoFocus />
        </Field>
      </form>
    </Modal>
  )
}
