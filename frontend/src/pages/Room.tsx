import { ArrowLeft, Clock3, Gavel, History, Radio, Trophy, WifiOff } from 'lucide-react';
import { useMemo, useRef, useState, type FormEvent } from 'react';
import { Link, useParams } from 'react-router-dom';
import { AuctionPhoto, AuctionStatus } from '../components/AuctionCard';
import { useSession } from '../components/Session';
import { useAuctionRoom } from '../hooks/useAuctionRoom';
import { useNow, useResource } from '../hooks/useResource';
import { ApiError, api } from '../services/api';
import { bidMessage, cents, engineLabel, money, requestId, timeRemaining } from '../utils/format';

export function Room() {
  const {id} = useParams();
  return id ? <AuctionRoom key={id} id={id}/> : null;
}

function AuctionRoom({id}: {id: string}) {
  const {auction, history, connection, error, paused, setPaused, sync} = useAuctionRoom(id);
  const {data: users} = useResource(api.users);
  const {session, signIn, signOut} = useSession();
  const now = useNow();
  const [amount, setAmount] = useState('');
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState<{text: string; success: boolean}>();
  const retry = useRef<{id: string; cents: number; bidder: string}>(undefined);
  const names = useMemo(() => new Map(users?.map(user => [user.id, user.name])), [users]);
  const person = (id: string | null) => id ? names.get(id) ?? `Bidder ${id.slice(0, 8)}` : 'No bids yet';

  async function sendBid(value: number | null) {
    if (!session) {
      signIn();
      return;
    }
    if (pending || !auction) return;
    if (value == null || value <= 0 || value > 1_000_000_000_000) {
      setNotice({text: 'Enter a valid bid amount with up to two decimal places.', success: false});
      return;
    }
    const previous = retry.current;
    const request_id = previous?.cents === value && previous.bidder === session.user.id ? previous.id : requestId();
    retry.current = {id: request_id, cents: value, bidder: session.user.id};
    setPending(true);
    setNotice(undefined);
    try {
      const result = await api.bid(id, value, request_id, session.token);
      const success = result.outcome === 'accepted';
      const detail = result.outcome === 'bid_too_low' && result.minimum_bid_cents != null ? ` The next minimum is ${money(result.minimum_bid_cents)}.` : '';
      setNotice({text: result.replayed ? `${bidMessage(result.outcome)} (original response)` : bidMessage(result.outcome) + detail, success});
      if (result.outcome === 'unauthorized') {
        signOut();
        signIn();
      }
      if (result.outcome === 'service_unavailable') {
        setAmount((value / 100).toFixed(2));
        setNotice({text: 'The bid response was interrupted. Submit the same amount to safely retry.', success: false});
        return;
      }
      retry.current = undefined;
      if (success) setAmount('');
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        signOut();
        signIn();
      }
      if (!(err instanceof ApiError) || err.status >= 500) setAmount((value / 100).toFixed(2));
      setNotice({text: err instanceof ApiError && err.status < 500 ? err.message : 'The bid response was interrupted. Submit the same amount to safely retry.', success: false});
    } finally {
      setPending(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void sendBid(cents(amount));
  }

  return <>
    <Link className="back-link view-link" to="/marketplace"><ArrowLeft size={16}/> Marketplace</Link>
    {!auction && <div className="empty panel"><h1>{error ? 'Auction unavailable' : 'Loading auction…'}</h1>{error && <p role="alert">{error}</p>}</div>}
    {auction && <>
      <div className="page-heading room-heading">
        <div><p className="category">{auction.category}</p><h1>{auction.name}</h1><p>Live auction room · {engineLabel(auction.engine)}</p></div>
        <div className={`connection ${connection === 'live' && !paused ? 'online' : ''}`} role="status">
          {connection === 'live' && !paused ? <Radio size={17}/> : <WifiOff size={17}/>}
          {paused ? 'Viewer disconnected' : connection === 'live' ? 'Live connection' : connection === 'connecting' ? 'Connecting…' : 'Reconnecting…'}
        </div>
      </div>
      <div className="room-grid">
        <section className="panel item-panel">
          <div className="room-photo"><AuctionPhoto auction={auction} large/><AuctionStatus auction={auction} now={now}/></div>
          <div className="panel-content"><h2>About this item</h2><p className="muted">{auction.description || 'No description provided.'}</p></div>
        </section>
        <section className="panel panel-content bid-panel">
          <span className="category">{auction.status === 'closed' ? 'Final price' : auction.bid_count ? 'Current highest bid' : 'Starting price'}</span>
          <p className="room-price">{money(auction.current_price_cents)}</p>
          <span className="muted">{auction.status === 'closed' ? 'Winner' : 'Leading bidder'} <strong>{person(auction.leader_id)}</strong></span>
          <div className="room-metrics">
            <div><span><Clock3 size={15}/> Time left</span><strong className="mono">{auction.status === 'closed' ? 'Ended' : timeRemaining(auction.deadline_ms, now)}</strong></div>
            <div><span><Gavel size={15}/> Minimum next bid</span><strong>{auction.status === 'open' ? money(auction.current_price_cents + auction.minimum_increment_cents) : '—'}</strong></div>
          </div>
          {auction.status === 'closed'
            ? <div className="notice success"><Trophy size={18}/>{auction.leader_id ? `${person(auction.leader_id)} won at ${money(auction.current_price_cents)}.` : 'Auction closed without a winner.'}</div>
            : auction.status === 'recovery_required'
              ? <p className="notice error">Bidding is paused while this auction is reconciled.</p>
              : auction.deadline_ms <= now
                ? <p className="notice">The deadline has passed. Finalizing the result.</p>
                : <form onSubmit={submit}>
                  <label htmlFor="bid-amount">Bid amount ($)</label>
                  <div className="bid-controls">
                    <input id="bid-amount" inputMode="decimal" placeholder={((auction.current_price_cents + auction.minimum_increment_cents) / 100).toFixed(2)} value={amount} onChange={event => setAmount(event.target.value)}/>
                    <button className="button primary" disabled={pending}><Gavel size={16}/> Place bid</button>
                  </div>
                  <button type="button" className="button secondary quick-bid" disabled={pending} onClick={() => void sendBid(auction.current_price_cents + auction.minimum_increment_cents)}>Bid {money(auction.current_price_cents + auction.minimum_increment_cents)}</button>
                  {!session && <p className="muted">Sign in with a demo account to bid.</p>}
                </form>}
          {notice && <p className={`notice ${notice.success ? 'success' : 'error'}`} role="status">{notice.text}</p>}
          {error && <p className="notice error" role="alert">{error}</p>}
        </section>
      </div>
      <section className="panel panel-content history" aria-labelledby="bid-history">
        <div className="section-heading">
          <h2 id="bid-history"><History size={19}/> Bid history</h2>
          <button className="button secondary" onClick={() => setPaused(!paused)}>{paused ? 'Reconnect viewer' : 'Disconnect viewer'}</button>
        </div>
        {!paused && sync && <p className="sync-summary muted">Last reconnect: {sync.replayed} {sync.replayed === 1 ? 'event' : 'events'} replayed, {sync.skipped} {sync.skipped === 1 ? 'event' : 'events'} covered by the snapshot.</p>}
        {history.length ? <div className="table-scroll"><table><thead><tr><th>Sequence</th><th>Bidder</th><th>Amount</th><th>Accepted at</th></tr></thead><tbody>
          {history.map(event => <tr key={event.sequence}><td className="mono">{event.sequence}</td><td>{person(event.bidder_id)}</td><td>{money(event.amount_cents)}</td><td>{new Date(event.occurred_at_ms).toLocaleTimeString()}</td></tr>)}
        </tbody></table></div> : <p className="muted">There are no accepted bids yet.</p>}
      </section>
    </>}
  </>;
}
