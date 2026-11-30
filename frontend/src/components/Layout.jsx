import { useEffect, useId, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { ROLE_HOME, ROLE_LABEL, useAuth } from '../auth/AuthContext'
import { Container } from './ui'
import AssistantDrawer from './AssistantDrawer'

const NAV = {
  clerk: [
    { to: '/clerk', label: 'Invoices', end: true },
    { to: '/clerk/upload', label: 'Upload' },
    { to: '/clerk/bulk', label: 'Bulk upload' },
    { to: '/clerk/vendors', label: 'Vendors' },
    { to: '/purchase-orders', label: 'Purchase orders' },
    { to: '/policies', label: 'Policies' },
  ],
  approver: [
    { to: '/approver', label: 'Approval queue', end: true },
    { to: '/approver/vendors', label: 'Vendors' },
    { to: '/purchase-orders', label: 'Purchase orders' },
    { to: '/policies', label: 'Policies' },
  ],
  auditor: [
    { to: '/auditor', label: 'Audit trail', end: true },
    { to: '/insights', label: 'Insights', end: true },
    { to: '/insights/oversight', label: 'Oversight' },
    { to: '/insights/budgets', label: 'Budgets' },
    { to: '/insights/ai', label: 'AI & controls' },
    { to: '/policies', label: 'Policies' },
  ],
  admin: [
    { to: '/insights', label: 'Dashboard', end: true },
    { to: '/insights/payments', label: 'Payments' },
    { to: '/insights/budgets', label: 'Budgets' },
    { to: '/admin/users', label: 'Users' },
    { to: '/admin/vendors', label: 'Vendors' },
    { to: '/insights/oversight', label: 'Oversight' },
    { to: '/insights/ai', label: 'AI & controls' },
    { to: '/policies', label: 'Policies' },
  ],
}

export function Logo({ to = '/' }) {
  return (
    <Link to={to} className="flex items-center gap-3 shrink-0">
      <span className="grid place-items-center size-9 bg-surface-dark">
        <svg viewBox="0 0 24 24" className="size-5" fill="none" aria-hidden>
          <path d="M6 3h9l3 3v15H6z" stroke="#fff" strokeWidth="1.8" />
          <path d="M9 11h6M9 15h6" stroke="#1c69d4" strokeWidth="1.8" />
        </svg>
      </span>
      <span className="text-[15px] font-bold text-ink leading-tight">
        Invoice<span className="font-light">Processing</span>
      </span>
    </Link>
  )
}

function initials(name = '') {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((s) => s[0].toUpperCase())
    .join('')
}

function UserIcon({ className = 'size-5' }) {
  return (
    <svg viewBox="0 0 24 24" className={className} fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
      <circle cx="12" cy="8" r="4" />
      <path d="M4 21c0-4.4 3.6-7 8-7s8 2.6 8 7" />
    </svg>
  )
}

/* Account button in the header: avatar icon that opens a dropdown with the
   user's details and the sign-out action. Closes on outside click, Escape
   and route change. */
function UserMenu({ user, onLogout }) {
  const location = useLocation()
  const [openedAt, setOpenedAt] = useState(null) // pathname the menu was opened on
  const open = openedAt === location.pathname // navigating away closes it
  const setOpen = (next) => setOpenedAt(next ? location.pathname : null)
  const rootRef = useRef(null)
  const buttonRef = useRef(null)
  const firstItemRef = useRef(null)
  const menuId = useId()

  useEffect(() => {
    if (!open) return
    firstItemRef.current?.focus()
    const onPointer = (e) => {
      if (!rootRef.current?.contains(e.target)) setOpenedAt(null)
    }
    const onKey = (e) => {
      if (e.key === 'Escape') {
        setOpenedAt(null)
        buttonRef.current?.focus()
      }
    }
    document.addEventListener('pointerdown', onPointer)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointer)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const userInitials = initials(user?.name)

  return (
    <div ref={rootRef} className="relative">
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setOpen(!open)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={menuId}
        aria-label={`Account menu for ${user?.name || 'user'}`}
        className={`flex items-center gap-1.5 h-10 pl-1 pr-2 border transition-colors outline-none focus-visible:border-ink ${
          open ? 'border-hairline-strong bg-surface-soft' : 'border-transparent hover:bg-surface-soft'
        }`}
      >
        <span className="grid place-items-center size-8 rounded-full bg-surface-strong text-ink text-[12px] font-bold">
          {userInitials || <UserIcon className="size-4" />}
        </span>
        <svg
          viewBox="0 0 24 24"
          className={`size-4 text-muted transition-transform ${open ? 'rotate-180' : ''}`}
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          aria-hidden
        >
          <path d="M6 9l6 6 6-6" />
        </svg>
      </button>

      {open && (
        <div
          id={menuId}
          role="menu"
          aria-label="Account"
          className="absolute right-0 top-full mt-2 w-72 bg-canvas border border-hairline-strong z-50"
        >
          <div className="flex items-center gap-3 p-4 border-b border-hairline">
            <span className="grid place-items-center size-11 shrink-0 rounded-full bg-surface-dark text-white text-[14px] font-bold">
              {userInitials || <UserIcon />}
            </span>
            <div className="min-w-0 leading-tight">
              <p className="text-[14px] font-bold text-ink truncate">{user?.name}</p>
              <p className="text-body-sm text-muted truncate" title={user?.email}>
                {user?.email}
              </p>
              <p className="caption text-primary font-bold mt-1 uppercase">{ROLE_LABEL[user?.role]}</p>
            </div>
          </div>
          <button
            ref={firstItemRef}
            type="button"
            role="menuitem"
            onClick={() => {
              setOpen(false)
              onLogout()
            }}
            className="w-full flex items-center gap-3 px-4 h-12 text-left text-[14px] text-ink outline-none hover:bg-surface-soft focus-visible:bg-surface-soft"
          >
            <svg viewBox="0 0 24 24" className="size-5 text-muted" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
              <path d="M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10" />
            </svg>
            Sign out
          </button>
        </div>
      )}
    </div>
  )
}

export default function Layout() {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [menuOpen, setMenuOpen] = useState(false)
  const [openedAt, setOpenedAt] = useState(location.pathname)
  const links = NAV[user?.role] || []

  // Close the mobile menu when the route changes.
  if (menuOpen && openedAt !== location.pathname) setMenuOpen(false)

  const handleLogout = () => {
    logout()
    navigate('/login', { replace: true })
  }

  const navLinkCls = ({ isActive }) =>
    `relative h-16 inline-flex items-center text-[14px] tracking-[0.3px] transition-colors ${
      isActive
        ? 'text-primary font-bold after:absolute after:inset-x-0 after:bottom-0 after:h-0.5 after:bg-primary'
        : 'text-ink font-normal hover:text-primary'
    }`

  return (
    <div className="min-h-screen flex flex-col">
      <header className="sticky top-0 z-40 bg-canvas border-b border-hairline">
        <Container className="h-16 flex items-center justify-between gap-6">
          <Logo to={ROLE_HOME[user?.role] || '/'} />

          <nav className="hidden md:flex items-center gap-5 xl:gap-8 flex-1 ml-6 min-w-0 overflow-x-auto whitespace-nowrap">
            {links.map((l) => (
              <NavLink key={l.to} to={l.to} end={l.end} className={navLinkCls}>
                {l.label}
              </NavLink>
            ))}
          </nav>

          <div className="hidden md:block shrink-0">
            <UserMenu user={user} onLogout={handleLogout} />
          </div>

          <button
            className="md:hidden grid place-items-center size-10 -mr-2"
            onClick={() => {
              setOpenedAt(location.pathname)
              setMenuOpen((o) => !o)
            }}
            aria-label="Menu"
            aria-expanded={menuOpen}
          >
            <svg viewBox="0 0 24 24" className="size-6" fill="none" stroke="currentColor" strokeWidth="1.8">
              {menuOpen ? <path d="M6 6l12 12M18 6L6 18" /> : <path d="M4 7h16M4 12h16M4 17h16" />}
            </svg>
          </button>
        </Container>

        {menuOpen && (
          <div className="md:hidden fixed inset-x-0 top-16 bottom-0 bg-canvas z-40 overflow-y-auto">
            <Container className="py-6 flex flex-col">
              {links.map((l) => (
                <NavLink
                  key={l.to}
                  to={l.to}
                  end={l.end}
                  className={({ isActive }) =>
                    `py-4 border-b border-hairline text-title-md ${isActive ? 'text-primary font-bold' : 'text-ink font-light'}`
                  }
                >
                  {l.label}
                </NavLink>
              ))}
              <div className="mt-8 flex items-center gap-3">
                <span className="grid place-items-center size-11 shrink-0 rounded-full bg-surface-dark text-white text-[14px] font-bold">
                  {initials(user?.name) || <UserIcon />}
                </span>
                <div className="min-w-0">
                  <p className="text-title-sm text-ink truncate">{user?.name}</p>
                  <p className="text-body-sm text-muted truncate">
                    {user?.email} · {ROLE_LABEL[user?.role]}
                  </p>
                </div>
              </div>
              <button onClick={handleLogout} className="mt-6 self-start label-upper text-ink">
                Sign out ›
              </button>
            </Container>
          </div>
        )}
      </header>

      <main className="flex-1">
        <Outlet />
        <AssistantDrawer />
      </main>

      <footer className="bg-surface-soft mt-section">
        <Container className="py-10 flex flex-col sm:flex-row gap-4 justify-between text-body-sm text-muted">
          <p>AI-Powered Invoice Processing &amp; Approval · Capstone Team 6</p>
          <p>
            Signed in as {user?.email} ({ROLE_LABEL[user?.role]})
          </p>
        </Container>
      </footer>
    </div>
  )
}
