import { useEffect, useState } from 'react';

export function useResource<T>(load: (signal: AbortSignal) => Promise<T>, interval = 0) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    setData(undefined);
    setError('');
    async function fetchData() {
      try {
        const next = await load(controller.signal);
        if (!controller.signal.aborted) {
          setData(next);
          setError('');
        }
      } catch (err) {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : 'Unable to load this data.');
      }
      if (interval && !controller.signal.aborted) timer = window.setTimeout(fetchData, interval);
    }
    void fetchData();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [load, interval]);
  return {data, error, loading: data === undefined && !error};
}

export function useNow() {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}
