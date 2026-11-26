import { lazy, Suspense } from 'react';
import { Link, Route, Routes } from 'react-router-dom';
import { Layout } from './components/Layout';
import { SessionProvider } from './components/Session';
import { Create } from './pages/Create';
import { Dashboard } from './pages/Dashboard';
import { Lab } from './pages/Lab';
import { Room } from './pages/Room';
import { System } from './pages/System';

const Experiments = lazy(async () => ({default: (await import('./pages/Experiments')).Experiments}));

export function App() {
  return <SessionProvider>
    <Routes>
      <Route element={<Layout/>}>
        <Route index element={<Dashboard key="dashboard"/>}/>
        <Route path="marketplace" element={<Dashboard marketplace key="marketplace"/>}/>
        <Route path="create" element={<Create/>}/>
        <Route path="auctions/:id" element={<Room/>}/>
        <Route path="system" element={<System/>}/>
        <Route path="experiments" element={<Suspense fallback={<p className="muted">Loading experiment results…</p>}><Experiments/></Suspense>}/>
        <Route path="lab" element={<Lab/>}/>
        <Route path="*" element={<div className="empty panel"><h1>Page not found</h1><Link className="view-link" to="/">Return to dashboard</Link></div>}/>
      </Route>
    </Routes>
  </SessionProvider>;
}
