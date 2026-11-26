import { ArrowUpRight, Clock3, Gavel, Package } from 'lucide-react';
import { Link } from 'react-router-dom';
import type { Auction } from '../types';
import { auctionImage, count, money, timeRemaining } from '../utils/format';

export function AuctionPhoto({auction, large = false}: {auction: Auction; large?: boolean}) {
  const image = auctionImage(auction);
  return <div className={`auction-photo ${large ? 'large-photo' : ''} ${image ? '' : 'photo-placeholder'}`}>
    {image ? <img src={image} alt="" loading={large ? 'eager' : 'lazy'}/> : <Package size={large ? 64 : 42} strokeWidth={1.1} aria-hidden="true"/>}
  </div>;
}

export function AuctionStatus({auction, now}: {auction: Auction; now: number}) {
  const status = auction.status !== 'open' ? auction.status : auction.deadline_ms <= now ? 'closing' : 'open';
  const text = {open: 'Live', closed: 'Closed', closing: 'Closing', recovery_required: 'Paused'}[status];
  return <span className={`badge status-badge ${status}`}><span className="dot"/>{text}</span>;
}

export function AuctionCard({auction, now}: {auction: Auction; now: number}) {
  const to = `/auctions/${auction.id}`;
  return <article className="auction-card panel">
    <Link className="card-image" to={to} aria-label={`Open ${auction.name}`}>
      <AuctionPhoto auction={auction}/>
      <AuctionStatus auction={auction} now={now}/>
    </Link>
    <div className="card-content">
      <p className="category">{auction.category}</p>
      <h3><Link to={to}>{auction.name}</Link></h3>
      <div className="card-values">
        <div><span>{auction.status === 'closed' ? 'Final price' : auction.bid_count ? 'Current bid' : 'Starting price'}</span><strong>{money(auction.current_price_cents)}</strong></div>
        <div><span><Clock3 size={13}/>{auction.status === 'closed' ? 'Ended' : 'Time left'}</span><strong className={auction.status === 'open' && auction.deadline_ms - now < 3600000 ? 'red-text' : ''}>{auction.status === 'closed' ? '—' : timeRemaining(auction.deadline_ms, now)}</strong></div>
      </div>
      <div className="card-footer">
        <span><Gavel size={14}/>{count(auction.bid_count)} {auction.bid_count === 1 ? 'bid' : 'bids'}</span>
        <Link className="view-link" to={to} aria-label={`View auction: ${auction.name}`}>View auction <ArrowUpRight size={14}/></Link>
      </div>
    </div>
  </article>;
}
