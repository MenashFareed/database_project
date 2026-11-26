import type { Auction } from '../types';

const currency = new Intl.NumberFormat('en-CA', {style: 'currency', currency: 'CAD', currencyDisplay: 'narrowSymbol'});
const quantity = new Intl.NumberFormat('en-CA');

export const money = (cents: number | null | undefined) => cents == null ? '—' : currency.format(cents / 100);
export const count = (amount: number | undefined) => amount == null ? '—' : quantity.format(amount);
export const label = (value: string) => value.replaceAll('_', ' ').replaceAll(/\b[a-z]/g, char => char.toUpperCase());
export const engineLabel = (engine?: string) => engine === 'redis' ? 'Redis' : engine === 'postgres' ? 'PostgreSQL' : '—';
export const eventLabel = (mode?: string) => mode === 'pubsub' ? 'Pub/Sub' : mode === 'streams' ? 'Streams' : '—';

export function cents(value: string) {
  const match = /^(\d{1,10})(?:\.(\d{1,2}))?$/.exec(value.trim());
  return match ? Number(match[1]) * 100 + Number((match[2] ?? '').padEnd(2, '0')) : null;
}

export function timeRemaining(deadline: number, now: number) {
  const seconds = Math.max(0, Math.ceil((deadline - now) / 1000));
  if (seconds >= 86400) return `${Math.floor(seconds / 86400)}d ${Math.floor(seconds % 86400 / 3600)}h`;
  if (seconds >= 3600) return `${Math.floor(seconds / 3600)}h ${Math.floor(seconds % 3600 / 60)}m`;
  return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
}

export function auctionImage(auction: Auction): string | undefined {
  const products: Record<string, string> = {
    'Fujifilm X100V': 'camera',
    'Vintage Running Sneakers': 'sneakers',
    'Studio Monitor Headphones': 'headphones',
    'Stainless Steel Field Watch': 'watch',
    'Direct Drive Turntable': 'turntable',
    'Portable Gaming Console': 'console',
  };
  return products[auction.name] ? `/images/${products[auction.name]}.webp` : undefined;
}

export function requestId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function bidMessage(outcome: string) {
  const messages: Record<string, string> = {
    accepted: 'Bid accepted',
    bid_too_low: 'Bid too low. Another bidder may have raised the price.',
    auction_closed: 'Auction closed. Bidding has ended.',
    not_found: 'This auction is unavailable.',
    request_conflict: 'This request ID already belongs to a different bid.',
    unauthorized: 'Choose a demo account to place a bid.',
    recovery_required: 'Bidding is paused while auction data is reconciled.',
    invalid_amount: 'Enter a valid bid amount.',
  };
  return messages[outcome] ?? label(outcome);
}
