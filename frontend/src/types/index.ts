export type Engine = 'redis' | 'postgres';
export type AuctionState = 'open' | 'closed' | 'recovery_required';

export interface Auction {
  id: string;
  name: string;
  description: string;
  category: string;
  starting_price_cents: number;
  minimum_increment_cents: number;
  current_price_cents: number;
  leader_id: string | null;
  status: AuctionState;
  bid_count: number;
  sequence: number;
  deadline_ms: number;
  engine: Engine;
}

export interface AuctionEvent {
  type: 'bid_accepted' | 'auction_closed';
  sequence: number;
  auction_id: string;
  bidder_id: string | null;
  amount_cents: number | null;
  request_id: string | null;
  occurred_at_ms: number;
}

export interface User {
  id: string;
  name: string;
  username: string;
  role: string;
}

export interface Session {
  token: string;
  user: User;
}

export interface Config {
  engine: Engine;
  event_mode: 'pubsub' | 'streams';
  persistence: string;
  app_mode: string;
}

export interface SystemStatus extends Config {
  redis: {healthy: boolean};
  postgres: {healthy: boolean};
  archive: Record<string, unknown>;
  closure: Record<string, unknown>;
  recovery: Record<string, unknown>;
  websocket_connections: number;
  accepted_bids: number;
  rejected_bids: number;
}

export interface BidResult {
  outcome: string;
  replayed: boolean;
  sequence?: number;
  current_price_cents?: number;
  minimum_bid_cents?: number;
  database_ack_ms?: number;
}

export interface CatalogItem {
  id: string;
  name: string;
  description: string;
  category: string;
  starting_price_cents?: number;
  minimum_increment_cents?: number;
}

export type Experiment = Record<string, unknown>;

export type RoomMessage =
  | {type: 'snapshot'; auction: Auction}
  | {type: 'event'; event: AuctionEvent}
  | {type: 'heartbeat'};

export interface NewAuction {
  name: string;
  description: string;
  category: string;
  starting_price_cents: number;
  minimum_increment_cents: number;
  duration_seconds: number;
  item_id?: string;
}
