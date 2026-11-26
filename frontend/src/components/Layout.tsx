import { Activity, ChevronRight, CircleHelp, FlaskConical, Gavel, LayoutDashboard, LogIn, LogOut, Menu, Plus, Radio, Store, X, ChartNoAxesCombined } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom';
import { useResource } from '../hooks/useResource';
import { api } from '../services/api';
import { engineLabel } from '../utils/format';
import { useSession } from './Session';

const pages = [
  {path: '/', text: 'Dashboard', icon: LayoutDashboard},
  {path: '/marketplace', text: 'Marketplace', icon: Store},
  {path: '/create', text: 'Create auction', icon: Plus},
  {path: '/system', text: 'System monitor', icon: Activity},
  {path: '/experiments', text: 'Experiments', icon: ChartNoAxesCombined},
  {path: '/lab', text: 'Demonstration lab', icon: FlaskConical},
];

function NavItem({page}: {page: typeof pages[number]}) {
  return <NavLink to={page.path} end={page.path === '/'} className="nav-item">
    <page.icon size={17} aria-hidden="true"/><span>{page.text}</span>
  </NavLink>;
}

export function Layout() {
  const {session, signIn, signOut} = useSession();
  const {data: status} = useResource(api.status, 8000);
  const location = useLocation();
  const [menu, setMenu] = useState(false);
  useEffect(() => setMenu(false), [location.pathname]);
  const page = pages.find(page => page.path === location.pathname)?.text ?? 'Live auction room';
  const healthy = status?.postgres.healthy && (status.engine !== 'redis' || status.redis.healthy);

  return <div className="app-shell">
    <a href="#main-content" className="skip">Skip to content</a>
    {menu && <button className="scrim" aria-label="Close menu" onClick={() => setMenu(false)}/>}
    <aside className={`sidebar ${menu ? 'shown' : ''}`}>
      <Link to="/" className="brand" aria-label="AuctionLab home">
        <span className="brand-mark"><Gavel size={22} strokeWidth={2}/></span>
        <span>Auction<span className="brand-accent">Lab</span><small>DATABASE RESEARCH</small></span>
      </Link>
      <button className="mobile-close icon-button" aria-label="Close navigation" onClick={() => setMenu(false)}><X size={20}/></button>
      <nav aria-label="Main navigation">
        <div className="nav-group"><p className="nav-label">Workspace</p>{pages.slice(0, 3).map(page => <NavItem key={page.path} page={page}/>)}</div>
        <div className="nav-group"><p className="nav-label">Research</p>{pages.slice(3).map(page => <NavItem key={page.path} page={page}/>)}</div>
      </nav>
      <div className="sidebar-footer">
        <Link to="/system" className="engine-panel">
          <Radio size={16} className={healthy ? 'green-text' : 'muted'}/>
          <span><strong>{status ? `${engineLabel(status.engine)} engine` : 'Database engine'}</strong><small>{healthy ? 'Services operational' : status ? 'Check service health' : 'Checking services…'}</small></span>
          <ChevronRight size={15} className="muted"/>
        </Link>
        <Link className="demo-help" to="/lab"><CircleHelp size={15}/> Local demo environment</Link>
      </div>
    </aside>
    <div className="site">
      <header className="topbar">
        <div className="breadcrumbs">
          <button className="mobile-menu icon-button" aria-label="Open navigation" onClick={() => setMenu(true)}><Menu size={22}/></button>
          <span>Workspace</span><ChevronRight size={13}/><strong>{page}</strong>
        </div>
        <div className="account">
          {session
            ? <><span className="avatar">{session.user.name.slice(0, 2).toUpperCase()}</span><span className="account-name">{session.user.name}</span><button className="icon-button" onClick={signOut} aria-label="Sign out" title="Sign out"><LogOut size={16}/></button></>
            : <button className="button secondary" onClick={signIn}><LogIn size={16}/> Sign in</button>}
        </div>
      </header>
      <main className="workspace" id="main-content"><Outlet/></main>
    </div>
  </div>;
}
