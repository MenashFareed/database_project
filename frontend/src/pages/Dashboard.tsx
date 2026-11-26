import { ArrowRight, CircleAlert, Database, Gavel, Layers3, Plus, Radio, Search, Timer } from 'lucide-react';
import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { AuctionCard } from '../components/AuctionCard';
import { useNow, useResource } from '../hooks/useResource';
import { api } from '../services/api';
import { count, engineLabel, eventLabel, timeRemaining } from '../utils/format';

export function Dashboard({marketplace = false}: {marketplace?: boolean}) {
  const {data: auctions, error} = useResource(api.auctions, 5000);
  const {data: config} = useResource(api.config, 15000);
  const now = useNow();
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all');
  const [category, setCategory] = useState('all');
  const [order, setOrder] = useState('ending');
  const active = auctions?.filter(auction => auction.status === 'open' && auction.deadline_ms > now);
  const categories = useMemo(() => Array.from(new Set(auctions?.map(auction => auction.category) ?? [])).sort(), [auctions]);
  const visible = (auctions ?? [])
    .filter(auction => filter === 'all' || (filter === 'open' ? auction.status === 'open' && auction.deadline_ms > now : auction.status === filter))
    .filter(auction => category === 'all' || auction.category === category)
    .filter(auction => `${auction.name} ${auction.category} ${auction.description}`.toLowerCase().includes(search.trim().toLowerCase()))
    .sort((a, b) => {
      if (order === 'newest') return b.deadline_ms - a.deadline_ms;
      if (order === 'price') return a.current_price_cents - b.current_price_cents;
      return Number(b.status === 'open') - Number(a.status === 'open') || a.deadline_ms - b.deadline_ms;
    });
  const metrics = [
    {label: 'Active auctions', icon: Layers3, value: count(active?.length), colour: 'accent', detail: 'Currently accepting bids'},
    {label: 'Accepted bids', icon: Gavel, value: count(auctions?.reduce((sum, auction) => sum + auction.bid_count, 0)), colour: 'violet', detail: 'Across listed auctions'},
    {label: 'Bidding engine', icon: Database, value: engineLabel(config?.engine), colour: config?.engine === 'postgres' ? 'blue' : 'accent', detail: 'Authoritative auction state'},
    {label: 'Event delivery', icon: Radio, value: config?.engine === 'postgres' ? 'SQL events' : eventLabel(config?.event_mode), colour: 'green', detail: 'Live WebSocket updates'},
  ];

  return <>
    <div className="page-heading">
      <div><h1>{marketplace ? 'Marketplace' : 'Auction dashboard'}</h1><p>{marketplace ? 'Browse live and closed auctions in the demo catalog.' : 'Track live auctions and explore your bidding infrastructure.'}</p></div>
      <Link to="/create" className="button primary"><Plus size={18}/> Create auction</Link>
    </div>
    {!marketplace && <div className="metrics" aria-label="Auction statistics">
      {metrics.map(metric => <article className="metric panel" key={metric.label}>
        <div className="metric-top"><span className={`metric-icon ${metric.colour}`}><metric.icon size={17}/></span><span>{metric.label}</span></div>
        <strong>{metric.value}</strong><small>{metric.detail}</small>
      </article>)}
    </div>}
    <section aria-labelledby="listings">
      <div className="section-heading">
        <div><h2 id="listings">{marketplace ? 'Auction catalog' : 'Auction listings'}</h2><p>{visible.length} {visible.length === 1 ? 'auction' : 'auctions'}</p></div>
        {!marketplace && <Link to="/marketplace" className="view-link">Go to marketplace <ArrowRight size={16}/></Link>}
      </div>
      <div className="market-controls">
        <div className="filters" role="group" aria-label="Filter by status">
          {[['all', 'All auctions'], ['open', 'Live'], ['closed', 'Closed']].map(([value, name]) => (
            <button key={value} type="button" aria-pressed={filter === value} className={filter === value ? 'selected' : ''} onClick={() => setFilter(value)}>{name}</button>
          ))}
        </div>
        <div className="filters-right">
          <label className="search"><Search size={16}/><input aria-label="Search auctions" placeholder="Search auctions" value={search} onChange={event => setSearch(event.target.value)}/></label>
          {marketplace && <select aria-label="Category" value={category} onChange={event => setCategory(event.target.value)}><option value="all">All categories</option>{categories.map(item => <option key={item}>{item}</option>)}</select>}
          <select aria-label="Sort auctions" value={order} onChange={event => setOrder(event.target.value)}><option value="ending">Ending soon</option><option value="newest">Latest closing</option><option value="price">Lowest price</option></select>
        </div>
      </div>
      {error && <p className="notice error" role="alert">{error}</p>}
      {!auctions && !error && <div className="auction-grid" aria-label="Loading auctions">{[0, 1, 2].map(index => <div className="panel skeleton" key={index}/>)}</div>}
      {!!auctions && (visible.length
        ? <div className="auction-grid">{visible.map(auction => <AuctionCard key={auction.id} auction={auction} now={now}/>)}</div>
        : <div className="empty panel"><CircleAlert size={25}/><h3>No matching auctions</h3><p>Change your filters or create a new auction.</p></div>)}
    </section>
    {!!active?.length && !marketplace && <section className="upcoming panel" aria-labelledby="upcoming">
      <h2 id="upcoming"><Timer size={19}/> Upcoming closures</h2>
      {active.sort((a, b) => a.deadline_ms - b.deadline_ms).slice(0, 4).map(auction => <Link key={auction.id} to={`/auctions/${auction.id}`}><span>{auction.name}</span><span className="mono">{timeRemaining(auction.deadline_ms, now)}</span></Link>)}
    </section>}
  </>;
}
