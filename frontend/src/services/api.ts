import type { Auction, AuctionEvent, BidResult, CatalogItem, Config, Experiment, NewAuction, Session, SystemStatus, User } from '../types';

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, options: {token?: string; body?: object; signal?: AbortSignal; bidOutcomes?: boolean} = {}): Promise<T> {
  const headers = new Headers();
  if (options.token) headers.set('Authorization', `Bearer ${options.token}`);
  if (options.body) headers.set('Content-Type', 'application/json');
  const response = await fetch(`/api${path}`, {
    headers,
    signal: options.signal,
    method: options.body ? 'POST' : 'GET',
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const data = await response.json().catch(() => undefined);
  if (data !== undefined && (response.ok || (options.bidOutcomes && typeof data?.outcome === 'string'))) return data as T;
  if (response.ok) throw new ApiError(502, 'The API returned an invalid response.');
  const detail = data?.detail;
  const message = typeof data?.message === 'string' ? data.message
    : typeof detail === 'string' ? detail
    : Array.isArray(detail) && detail[0]?.msg ? detail[0].msg
    : `The API returned HTTP ${response.status}.`;
  throw new ApiError(response.status, message);
}

export const api = {
  config: (signal?: AbortSignal) => request<Config>('/config', {signal}),
  status: (signal?: AbortSignal) => request<SystemStatus>('/system/status', {signal}),
  users: (signal?: AbortSignal) => request<User[]>('/users', {signal}),
  items: (signal?: AbortSignal) => request<CatalogItem[]>('/items', {signal}),
  login: (username: string) => request<Session>('/auth/demo-login', {body: {username}}),
  auctions: (signal?: AbortSignal) => request<Auction[]>('/auctions', {signal}),
  auction: (id: string, signal?: AbortSignal) => request<Auction>(`/auctions/${id}`, {signal}),
  bids: (id: string, signal?: AbortSignal) => request<AuctionEvent[]>(`/auctions/${id}/bids`, {signal}),
  create: (body: NewAuction, token: string) => request<Auction>('/auctions', {body, token}),
  bid: (id: string, amount_cents: number, request_id: string, token: string) =>
    request<BidResult>(`/auctions/${id}/bid`, {token, body: {amount_cents, request_id}, bidOutcomes: true}),
  experiments: (signal?: AbortSignal) => request<Experiment[]>('/experiments', {signal}),
  experiment: (id: string, signal?: AbortSignal) => request<Experiment>(`/experiments/${encodeURIComponent(id)}`, {signal}),
};
