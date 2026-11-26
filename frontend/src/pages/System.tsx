import { Activity, Archive, CheckCircle2, CircleAlert, Database, Gavel, Radio, Timer } from 'lucide-react';
import { useResource } from '../hooks/useResource';
import { api } from '../services/api';
import { count, engineLabel, eventLabel, label } from '../utils/format';

function statusText(value: unknown) {
  if (value == null) return 'Unavailable';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function WorkerStatus({title, data, icon: Icon}: {title: string; data?: Record<string, unknown>; icon: typeof Activity}) {
  const entries = data && Object.entries(data);
  return <section className="panel panel-content worker-status"><h2><Icon size={19}/> {title}</h2>
    {entries?.length ? <dl className="details">{entries.map(([name, value]) => <div key={name}><dt>{label(name)}</dt><dd>{statusText(value)}</dd></div>)}</dl> : <p className="muted">No worker data reported.</p>}
  </section>;
}

export function System() {
  const {data, error} = useResource(api.status, 4000);
  const databases = [{key: 'redis' as const, name: 'Redis', colour: 'accent'}, {key: 'postgres' as const, name: 'PostgreSQL', colour: 'blue'}];
  return <>
    <div className="page-heading"><div><h1>System monitor</h1><p>Service health, live delivery, worker state and archival integrity.</p></div></div>
    {error && <p className="notice error" role="alert">{error}</p>}
    <div className="metrics system-metrics">
      {databases.map(db => <section key={db.key} className="panel metric">
        <div className="metric-top"><span className={`metric-icon ${db.colour}`}><Database size={18}/></span>{db.name}</div>
        <strong>{data == null ? 'Checking…' : data[db.key].healthy ? 'Healthy' : 'Unavailable'}</strong>
        <small>{data?.engine === db.key ? 'Authoritative bidding engine' : db.key === 'postgres' ? 'Catalog and archive store' : 'Redis service'}</small>
      </section>)}
      <section className="panel metric"><div className="metric-top"><span className="metric-icon green"><Radio size={18}/></span>WebSocket connections</div><strong>{count(data?.websocket_connections)}</strong><small>{data?.engine === 'postgres' ? 'Committed SQL events' : eventLabel(data?.event_mode)}</small></section>
      <section className="panel metric"><div className="metric-top"><span className="metric-icon violet"><Gavel size={18}/></span>Bid outcomes</div><strong>{count(data?.accepted_bids)} <span className="muted">/</span> {count(data?.rejected_bids)}</strong><small>Accepted / rejected since API start</small></section>
    </div>
    <section className="panel panel-content architecture">
      <div className="section-heading"><h2>Active architecture</h2>{data && <span className="badge">{engineLabel(data.engine)} · {label(data.app_mode)}</span>}</div>
      <div className="architecture-flow" aria-label="A browser sends bids to FastAPI and receives live committed events">
        <div><Radio size={22}/><strong>Browser</strong><small>REST + WebSocket</small></div><span>↔</span>
        <div><Activity size={22}/><strong>FastAPI</strong><small>Shared auction contracts</small></div><span>↔</span>
        <div><Database size={22}/><strong>{engineLabel(data?.engine)}</strong><small>{data?.engine === 'postgres' ? 'Row lock + transaction' : data ? 'Atomic Lua + Stream' : 'Determining engine'}</small></div>
      </div>
      <dl className="details">
        <div><dt>Redis persistence</dt><dd>{data ? label(data.persistence) : 'Checking'}</dd></div>
        <div><dt>Event delivery</dt><dd>{data?.engine === 'postgres' ? 'Committed SQL events' : eventLabel(data?.event_mode)}</dd></div>
      </dl>
    </section>
    <div className="worker-grid">
      <WorkerStatus title="Archival worker" icon={Archive} data={data?.archive}/>
      <WorkerStatus title="Closure worker" icon={Timer} data={data?.closure}/>
      <WorkerStatus title="Recovery status" icon={data?.recovery?.required ? CircleAlert : CheckCircle2} data={data?.recovery}/>
    </div>
  </>;
}
