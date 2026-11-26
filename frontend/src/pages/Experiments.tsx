import { BarChart3, FlaskConical } from 'lucide-react';
import { useMemo, useState } from 'react';
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { useResource } from '../hooks/useResource';
import { api } from '../services/api';
import type { Experiment } from '../types';
import { engineLabel, eventLabel, label } from '../utils/format';

const readingLabels: Record<string, string> = {
  requests_per_second: 'Requests per second', accepted_per_second: 'Accepted bids per second', p50_ms: 'P50 HTTP latency (ms)',
  p95_ms: 'P95 HTTP latency (ms)', p99_ms: 'P99 HTTP latency (ms)', database_ack_p95_ms: 'P95 database acknowledgement (ms)',
  websocket_p95_ms: 'P95 WebSocket delivery (ms)', recovery_seconds: 'Recovery time (s)',
  missing_acknowledged: 'Missing acknowledged bids', duplicate_archive_records: 'Duplicate archive records',
  mean_system_cpu_percent: 'Mean system CPU (%)', mean_system_memory_mib: 'Mean system memory (MiB)',
};

const dimensions = new Set(['id', 'run_id', 'clients', 'seed', 'repetition', 'started', 'warmup', 'seconds', 'duration']);
const text = (value: unknown) => value == null ? '—' : String(value);
const formatNumeric = new Intl.NumberFormat('en-CA', {maximumFractionDigits: 3});

export function Experiments() {
  const {data, loading, error} = useResource(api.experiments, 20000);
  const [engine, setEngine] = useState('all');
  const [contention, setContention] = useState('all');
  const [scenario, setScenario] = useState('all');
  const [persistence, setPersistence] = useState('all');
  const [delivery, setDelivery] = useState('all');
  const [traffic, setTraffic] = useState('all');
  const [metric, setMetric] = useState('requests_per_second');
  const [selected, setSelected] = useState<Experiment>();
  const options = (dimension: string) => [...new Set((data ?? []).map(run => text(run[dimension])).filter(value => value !== '—'))];
  const rows = useMemo(() => (data ?? []).filter(run => (
    (engine === 'all' || run.engine === engine) &&
    (contention === 'all' || run.contention === contention) &&
    (scenario === 'all' || run.scenario === scenario) &&
    (persistence === 'all' || run.persistence === persistence) &&
    (delivery === 'all' || run.event_mode === delivery) &&
    (traffic === 'all' || run.traffic === traffic)
  )), [data, engine, contention, scenario, persistence, delivery, traffic]);
  const measurements = useMemo(() => [...new Set(rows
    .flatMap(run => Object.entries(run).flatMap(([key, value]) => typeof value === 'number' && !dimensions.has(key) ? [key] : [])))],
    [rows]);
  const current = measurements.includes(metric) ? metric : measurements[0];
  const points = current ? rows.filter(run => typeof run[current] === 'number').slice(0, 96).map((run, index) => ({
    run: run.id ?? run.run_id ?? `Run ${index + 1}`, label: run.clients == null ? `#${index + 1}` : `${run.clients} · #${index + 1}`,
    Redis: run.engine === 'redis' ? run[current] : undefined,
    PostgreSQL: run.engine === 'postgres' ? run[current] : undefined,
    Other: run.engine !== 'postgres' && run.engine !== 'redis' ? run[current] : undefined,
  })) : [];
  const series = ['Redis', 'PostgreSQL', 'Other'].filter(name => points.some(point => point[name as 'Redis' | 'PostgreSQL' | 'Other'] != null));

  return <>
    <div className="page-heading"><div><h1>Experiments</h1><p>Inspect measured performance and recovery across completed runs.</p></div></div>
    {error && <p className="notice error" role="alert">{error}</p>}
    {loading && <p className="muted">Loading experiment results…</p>}
    {data && !data.length && <section className="empty panel"><BarChart3 size={28}/><h2>No completed experiments</h2><p>Run a benchmark and generate its analysis from the repository root.</p><pre>powershell -File scripts/benchmark.ps1 -Preset quick{'\n'}powershell -File scripts/analyse.ps1</pre></section>}
    {!!data?.length && <>
      <div className="market-controls research-filters">
        <label>Engine <select value={engine} onChange={event => {setEngine(event.target.value); setSelected(undefined)}}><option value="all">All engines</option><option value="redis">Redis</option><option value="postgres">PostgreSQL</option></select></label>
        <label>Contention <select value={contention} onChange={event => {setContention(event.target.value); setSelected(undefined)}}><option value="all">All contention</option><option value="high">High</option><option value="low">Low</option></select></label>
        <label>Scenario <select value={scenario} onChange={event => {setScenario(event.target.value); setSelected(undefined)}}><option value="all">All scenarios</option>{options('scenario').map(value => <option key={value} value={value}>{label(value)}</option>)}</select></label>
        <label>Traffic <select value={traffic} onChange={event => {setTraffic(event.target.value); setSelected(undefined)}}><option value="all">All traffic</option>{options('traffic').map(value => <option key={value} value={value}>{label(value)}</option>)}</select></label>
        <label>Persistence <select value={persistence} onChange={event => {setPersistence(event.target.value); setSelected(undefined)}}><option value="all">All persistence</option>{options('persistence').map(value => <option key={value} value={value}>{label(value)}</option>)}</select></label>
        <label>Event mode <select value={delivery} onChange={event => {setDelivery(event.target.value); setSelected(undefined)}}><option value="all">All events</option>{options('event_mode').map(value => <option key={value} value={value}>{eventLabel(value) === '—' ? label(value) : eventLabel(value)}</option>)}</select></label>
        {!!measurements.length && <label>Measurement <select value={current} onChange={event => setMetric(event.target.value)}>{measurements.map(key => <option key={key} value={key}>{readingLabels[key] ?? label(key)}</option>)}</select></label>}
      </div>
      <section className="panel panel-content">
        <div className="section-heading"><h2><BarChart3 size={20}/> {current ? readingLabels[current] ?? label(current) : 'Experiment measurements'}</h2><span className="badge">{points.length} measured runs</span></div>
        {points.length ? <><p className="muted">Each bar shows an individual run. Labels show client count and run order where available.</p>
          <div className="chart" role="img" aria-label={`${readingLabels[current] ?? label(current)} by run`}>
            <ResponsiveContainer width="100%" height={300}>
              <BarChart data={points} margin={{top: 18, right: 12, left: 4, bottom: 8}}>
                <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#32343d"/>
                <XAxis dataKey="label" tick={{fill: '#adb0bd', fontSize: 11}} stroke="#41444e"/>
                <YAxis tick={{fill: '#adb0bd', fontSize: 11}} stroke="#41444e"/>
                <Tooltip contentStyle={{backgroundColor: '#21222a', border: '1px solid #464956', borderRadius: 8}} labelFormatter={(_label, values) => text(values[0]?.payload.run)} cursor={{fill: '#ffffff0a'}}/>
                <Legend/>
                {series.map(key => <Bar key={key} dataKey={key} fill={key === 'Redis' ? '#f27370' : key === 'PostgreSQL' ? '#69a5ff' : '#b39cfc'} radius={[4, 4, 0, 0]} />)}
              </BarChart>
            </ResponsiveContainer>
          </div></> : <p className="muted">No runs report this measurement for the selected settings.</p>}
      </section>
      <section className="panel panel-content history">
        <h2><FlaskConical size={19}/> Run data</h2>
        <div className="table-scroll"><table><thead><tr><th>Run</th><th>Engine</th><th>Clients</th><th>Contention</th><th>Traffic</th><th>Persistence</th><th>Event mode</th><th>{current ? readingLabels[current] ?? label(current) : 'Measurement'}</th></tr></thead><tbody>
          {rows.map((run, index) => <tr key={text(run.id ?? run.run_id ?? index)}><td><button type="button" className="view-link" onClick={() => setSelected(run)}>{text(run.id ?? run.run_id ?? `Run ${index + 1}`)}</button></td><td>{engineLabel(text(run.engine))}</td><td>{text(run.clients)}</td><td>{text(run.contention)}</td><td>{text(run.traffic)}</td><td>{text(run.persistence)}</td><td>{eventLabel(text(run.event_mode))}</td><td>{current && typeof run[current] === 'number' ? formatNumeric.format(run[current]) : '—'}</td></tr>)}
        </tbody></table></div>
        {selected && <div className="run-detail"><h3>Run {text(selected.id ?? selected.run_id)}</h3><pre>{JSON.stringify(selected, null, 2)}</pre></div>}
      </section>
    </>}
  </>;
}
