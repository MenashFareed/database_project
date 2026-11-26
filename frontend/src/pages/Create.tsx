import { Gavel, Plus, ShieldCheck } from 'lucide-react';
import { useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import { useSession } from '../components/Session';
import { useResource } from '../hooks/useResource';
import { api } from '../services/api';
import { cents } from '../utils/format';

const defaults = {name: '', description: '', category: '', starting: '', increment: '5.00', duration: '3600'};

export function Create() {
  const {session, signIn, signOut} = useSession();
  const {data: items} = useResource(api.items);
  const navigate = useNavigate();
  const [fields, setFields] = useState(defaults);
  const [itemId, setItemId] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const updateField = (field: keyof typeof fields, value: string) => {
    setFields(previous => ({...previous, [field]: value}));
    if (['name', 'description', 'category'].includes(field)) setItemId('');
  };

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!session || pending) return;
    const starting = cents(fields.starting);
    const increment = cents(fields.increment);
    const duration = Number(fields.duration);
    if (starting == null || increment == null || increment <= 0 || starting + increment > 1_000_000_000_000 || !Number.isInteger(duration) || duration <= 0 || duration > 2_592_000) {
      setError('Enter valid prices, a positive increment and a whole number of seconds.');
      return;
    }
    setPending(true);
    setError('');
    try {
      const auction = await api.create({
        name: fields.name.trim(), description: fields.description.trim(), category: fields.category.trim(),
        starting_price_cents: starting, minimum_increment_cents: increment, duration_seconds: duration,
        ...(itemId ? {item_id: itemId} : {}),
      }, session.token);
      navigate(`/auctions/${auction.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to publish auction.');
    } finally {
      setPending(false);
    }
  }

  return <>
    <div className="page-heading"><div><h1>Create auction</h1><p>Publish a synthetic item with a starting price and a fixed deadline.</p></div></div>
    <section className="panel panel-content create-panel">
      {session?.user.role !== 'admin' && <div className="notice"><ShieldCheck size={18}/><span>Publishing requires the demo admin account.</span><button className="button secondary" onClick={() => {signOut(); signIn()}}>{session ? 'Switch account' : 'Sign in'}</button></div>}
      <form onSubmit={submit}>
        <h2><Gavel size={18}/> Auction details</h2>
        {!!items?.length && <label>Synthetic item catalog<select value={itemId} onChange={event => {
          const item = items.find(item => item.id === event.target.value);
          setItemId(event.target.value);
          setFields(item ? {...defaults, name: item.name, description: item.description, category: item.category, starting: item.starting_price_cents == null ? '' : (item.starting_price_cents / 100).toFixed(2), increment: item.minimum_increment_cents == null ? defaults.increment : (item.minimum_increment_cents / 100).toFixed(2)} : defaults);
        }}><option value="">Custom item</option>{items.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>}
        <label>Item name<input required maxLength={120} value={fields.name} onChange={event => updateField('name', event.target.value)} placeholder="e.g. Studio headphones"/></label>
        <label>Description<textarea required rows={4} maxLength={1500} value={fields.description} onChange={event => updateField('description', event.target.value)} placeholder="Describe the item for bidders"/></label>
        <label>Category<input required maxLength={60} value={fields.category} onChange={event => updateField('category', event.target.value)} placeholder="e.g. Audio"/></label>
        <div className="form-row">
          <label>Starting price ($)<input required inputMode="decimal" value={fields.starting} onChange={event => updateField('starting', event.target.value)} placeholder="0.00"/></label>
          <label>Minimum increment ($)<input required inputMode="decimal" value={fields.increment} onChange={event => updateField('increment', event.target.value)}/></label>
          <label>Duration (seconds)<input required type="number" min={1} max={2592000} step={1} value={fields.duration} onChange={event => updateField('duration', event.target.value)}/></label>
        </div>
        {error && <p className="notice error" role="alert">{error}</p>}
        <button className="button primary" disabled={pending || session?.user.role !== 'admin'}><Plus size={17}/>{pending ? 'Publishing…' : 'Publish auction'}</button>
      </form>
    </section>
  </>;
}
