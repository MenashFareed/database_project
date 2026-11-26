import { useEffect, useRef, useState } from 'react';
import { api } from '../services/api';
import type { Auction, AuctionEvent, RoomMessage } from '../types';

type Connection = 'connecting' | 'live' | 'reconnecting';

export function useAuctionRoom(id: string) {
  const [auction, setAuction] = useState<Auction>();
  const [history, setHistory] = useState<AuctionEvent[]>([]);
  const [connection, setConnection] = useState<Connection>('connecting');
  const [error, setError] = useState('');
  const [paused, setPaused] = useState(false);
  const sequence = useRef(0);
  useEffect(() => {
    const controller = new AbortController();
    let socket: WebSocket | undefined;
    let retry: number | undefined;
    let watchdog: number | undefined;
    let attempt = 0;

    let synchronized = false;

    function mergeHistory(events: AuctionEvent[]) {
      setHistory(previous => {
        const merged = new Map(previous.map(event => [event.sequence, event]));
        for (const event of events) {
          if (event.type === 'bid_accepted') merged.set(event.sequence, event);
        }
        return [...merged.values()].sort((a, b) => a.sequence - b.sequence).slice(-100);
      });
    }

    async function readSnapshot() {
      try {
        const current = await api.auction(id, controller.signal);
        if (controller.signal.aborted) return;
        setAuction(previous => !previous || previous.sequence <= current.sequence ? current : previous);
        setError('');
        const bids = await api.bids(id, controller.signal);
        if (!controller.signal.aborted) mergeHistory(bids);
      } catch (err) {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : 'Unable to load auction.');
      }
    }

    function connect() {
      if (controller.signal.aborted) return;
      const url = new URL(`/ws/auctions/${id}`, location.href);
      url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      if (sequence.current) url.searchParams.set('after', String(sequence.current));
      const ws = new WebSocket(url);
      socket = ws;
      synchronized = false;
      const resetWatchdog = () => {
        window.clearTimeout(watchdog);
        watchdog = window.setTimeout(() => ws.close(), 50000);
      };
      resetWatchdog();

      ws.onmessage = ({data}) => {
        if (controller.signal.aborted) return;
        resetWatchdog();
        let message: RoomMessage;
        try {
          message = JSON.parse(data);
        } catch {
          ws.close();
          return;
        }
        if (message.type === 'snapshot') {
          if (message.auction.sequence !== sequence.current) void readSnapshot();
          sequence.current = message.auction.sequence;
          synchronized = true;
          attempt = 0;
          setError('');
          setAuction(message.auction);
          setConnection('live');
        }
        if (message.type === 'event') {
          const event = message.event;
          if (event.sequence <= sequence.current) return;
          if (synchronized && event.sequence !== sequence.current + 1) {
            void readSnapshot();
            ws.close();
            return;
          }
          sequence.current = event.sequence;
          mergeHistory([event]);
          setAuction(previous => {
            if (!previous || event.sequence <= previous.sequence) return previous;
            return {
              ...previous,
              sequence: event.sequence,
              current_price_cents: event.amount_cents ?? previous.current_price_cents,
              leader_id: event.bidder_id ?? previous.leader_id,
              bid_count: previous.bid_count + Number(event.type === 'bid_accepted'),
              status: event.type === 'auction_closed' ? 'closed' : previous.status,
            };
          });
        }
      };
      ws.onerror = () => ws.close();
      ws.onclose = () => {
        if (controller.signal.aborted) return;
        window.clearTimeout(watchdog);
        setConnection('reconnecting');
        retry = window.setTimeout(connect, Math.min(15000, 500 * (2 ** Math.min(attempt, 5))));
        attempt += 1;
      };
    }

    void readSnapshot();
    if (!paused) connect();
    return () => {
      controller.abort();
      window.clearTimeout(retry);
      window.clearTimeout(watchdog);
      if (socket) {
        socket.onclose = null;
        if (socket.readyState === WebSocket.OPEN) socket.close();
        if (socket.readyState === WebSocket.CONNECTING) socket.onopen = () => socket?.close();
      }
    };
  }, [id, paused]);
  return {auction, history, connection, error, paused, setPaused};
}
