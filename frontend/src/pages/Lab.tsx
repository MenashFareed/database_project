import { ArrowUpRight, Clock3, Copy, FlaskConical, Gavel, Radio, ShieldAlert, Workflow } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useSession } from '../components/Session';
import { useNow, useResource } from '../hooks/useResource';
import { api } from '../services/api';
import type { BidResult } from '../types';
import { bidMessage, money, requestId } from '../utils/format';

type Demo = 'compete' | 'retry' | 'closed';

export function Lab() {
  const {session, signIn} = useSession();
  const {data: auctions} = useResource(api.auctions, 10000);
  const now = useNow();
  const [id, setId] = useState('');
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<{amount: number; responses: BidResult[]; title: string}>();
  const [error, setError] = useState('');
  const auction = auctions?.find(auction => auction.id === id);
  const live = auction?.status === 'open' && auction.deadline_ms > now;

  async function run(demo: Demo) {
    if (!session) {
      signIn();
      return;
    }
    if (!id || pending) return;
    setPending(true);
    setResult(undefined);
    setError('');
    try {
      const current = await api.auction(id);
      const amount = current.current_price_cents + current.minimum_increment_cents;
      const key = requestId();
      const place = (request: string) => api.bid(id, amount, request, session.token);
      const responses = demo === 'closed' ? [await place(key)] : await Promise.all([place(key), place(demo === 'retry' ? key : requestId())]);
      const titles = {compete: 'Competing bids', retry: 'Duplicate request', closed: 'Post-deadline bid'};
      setResult({amount, responses, title: titles[demo]});
    } catch (err) {
      setError(err instanceof Error ? err.message : 'The demonstration request failed.');
    } finally {
      setPending(false);
    }
  }

  return <>
    <div className="page-heading"><div><h1>Demonstration lab</h1><p>Exercise auction invariants on local synthetic data.</p></div></div>
    <section className="panel panel-content lab-runner">
      <h2><FlaskConical size={20}/> Bidding scenarios</h2>
      <p className="muted">These actions submit actual bids to the selected demo auction as your signed-in account.</p>
      <label>Demo auction<select value={id} onChange={event => {setId(event.target.value); setResult(undefined); setError('')}} disabled={pending}>
        <option value="">Choose an auction</option>
        {auctions?.map(item => <option key={item.id} value={item.id}>{item.name} · {item.status}</option>)}
      </select></label>
      <div className="lab-buttons">
        <button className="button secondary" disabled={!live || pending} onClick={() => void run('compete')}><Gavel size={17}/> Simultaneous bids</button>
        <button className="button secondary" disabled={!live || pending} onClick={() => void run('retry')}><Copy size={17}/> Duplicate request</button>
        <button className="button secondary" disabled={!auction || live || pending || auction.status === 'recovery_required'} onClick={() => void run('closed')}><Clock3 size={17}/> Bid after deadline</button>
      </div>
      {pending && <p className="muted" role="status">Submitting bids…</p>}
      {error && <p className="notice error" role="alert">{error}</p>}
      {result && <div className="run-detail" role="status"><h3>{result.title} · {money(result.amount)}</h3><ol>{result.responses.map((response, index) => <li key={index}>{bidMessage(response.outcome)}{response.replayed ? ' · original response replayed' : ''}{response.sequence != null ? ` · sequence ${response.sequence}` : ''}</li>)}</ol></div>}
    </section>
    <div className="worker-grid">
      <section className="panel panel-content"><h2><Radio size={19}/> Disconnect a viewer</h2><p className="muted">Open the same auction in two browser sessions. Disconnect the viewer in one room, place a bid in the other, then reconnect.</p><Link className="view-link" to={id ? `/auctions/${id}` : '/marketplace'}>Open auction room <ArrowUpRight size={16}/></Link></section>
      <section className="panel panel-content"><h2><Workflow size={19}/> Pub/Sub and Streams</h2><p className="muted">Pub/Sub recovers the current snapshot after a missed update. Streams can replay retained events from the last sequence. Use the reliability runner to measure the difference.</p><Link className="view-link" to="/experiments">View experiment results <ArrowUpRight size={16}/></Link></section>
      <section className="panel panel-content"><h2><ShieldAlert size={19}/> Archival interruption</h2><p className="muted">Run the repository's reliability script in its isolated local stack. Watch pending entries and archival recovery in the recorded results.</p><Link className="view-link" to="/system">Open system monitor <ArrowUpRight size={16}/></Link></section>
    </div>
  </>;
}
