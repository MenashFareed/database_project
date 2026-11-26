import { LogIn, X } from 'lucide-react';
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { api } from '../services/api';
import type { Session } from '../types';

interface SessionState {
  session: Session | null;
  signIn: () => void;
  signOut: () => void;
}

const SessionContext = createContext<SessionState>({session: null, signIn() {}, signOut() {}});
export const useSession = () => useContext(SessionContext);

export function SessionProvider({children}: {children: ReactNode}) {
  const [session, setSession] = useState<Session | null>(() => {
    try {
      return JSON.parse(window.sessionStorage.getItem('auctionlab-session') ?? 'null');
    } catch {
      return null;
    }
  });
  const [open, setOpen] = useState(false);
  const signOut = () => {
    window.sessionStorage.removeItem('auctionlab-session');
    setSession(null);
  };
  return (
    <SessionContext.Provider value={{session, signIn: () => setOpen(true), signOut}}>
      {children}
      {open && <LoginDialog close={() => setOpen(false)} signIn={next => {
        window.sessionStorage.setItem('auctionlab-session', JSON.stringify(next));
        setSession(next);
        setOpen(false);
      }} />}
    </SessionContext.Provider>
  );
}

function LoginDialog({close, signIn}: {close: () => void; signIn: (session: Session) => void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [users, setUsers] = useState<Awaited<ReturnType<typeof api.users>>>([]);
  const [username, setUsername] = useState('demo_admin');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    dialog.current?.showModal();
    const controller = new AbortController();
    void api.users(controller.signal).then(setUsers).catch(err => {
      if (!controller.signal.aborted) setError(err.message);
    });
    return () => controller.abort();
  }, []);

  return <dialog ref={dialog} className="login-dialog panel" onCancel={close} aria-labelledby="login-title">
    <form onSubmit={async event => {
      event.preventDefault();
      setBusy(true);
      setError('');
      try {
        signIn(await api.login(username));
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Sign-in failed.');
      } finally {
        setBusy(false);
      }
    }}>
      <button type="button" className="icon-button dialog-close" onClick={close} aria-label="Close sign in"><X size={18}/></button>
      <div className="metric-icon accent"><LogIn size={20}/></div>
      <h2 id="login-title">Sign in to AuctionLab</h2>
      <p className="muted">Choose a synthetic account for this local demo. The demo admin can also publish auctions.</p>
      <label htmlFor="demo-account">Demo account</label>
      <select id="demo-account" value={username} onChange={event => setUsername(event.target.value)} disabled={!users.length} autoFocus>
        {!users.length && <option value="demo_admin">Loading accounts…</option>}
        {users.slice().sort((a, b) => Number(b.role === 'admin') - Number(a.role === 'admin')).map(user => (
          <option key={user.id} value={user.username}>{user.name} ({user.username})</option>
        ))}
      </select>
      {error && <p className="notice error" role="alert">{error}</p>}
      <button type="submit" className="button primary" disabled={busy || !users.length}>{busy ? 'Signing in…' : 'Continue as bidder'}</button>
    </form>
  </dialog>;
}
