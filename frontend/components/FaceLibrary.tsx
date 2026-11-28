"use client";

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSession } from '@/lib/session';
import { fetchCameraNames, type CameraNames } from '@/lib/cameraNames';
import { ago, changeFaces, fetchDuplicates, fetchFaces, keeper, label, photoTime, photoUrl, type Duplicate, type FaceAction, type Identity } from '@/lib/faces';

type Filter = 'all' | 'unnamed' | 'named';

export function FaceLibrary() {
  const user = useSession();
  const admin = user?.role === 'admin';
  const [faces, setFaces] = useState<Identity[] | null>(null);
  const [configured, setConfigured] = useState(true);
  const [pairs, setPairs] = useState<Duplicate[]>([]);
  const [cameras, setCameras] = useState<CameraNames>({});
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>('all');
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const data = await fetchFaces();
      setFaces(data.identities);
      setConfigured(data.configured);
      setPairs(await fetchDuplicates());
      setError(null);
    } catch (err) { setError((err as Error).message); }
  }, []);

  useEffect(() => {
    fetchCameraNames().then(setCameras);
    refresh();
    const timer = setInterval(refresh, 15_000); // new faces keep arriving from the cameras
    return () => clearInterval(timer);
  }, [refresh]);

  const run = async (body: FaceAction): Promise<boolean> => {
    setBusy(true);
    let ok = false;
    try {
      setFaces(await changeFaces(body));
      setPairs(await fetchDuplicates());
      setSelected(new Set());
      setError(null);
      ok = true;
    } catch (err) { setError((err as Error).message); }
    setBusy(false);
    return ok;
  };

  const byId = useMemo(() => new Map((faces ?? []).map(f => [f.id, f])), [faces]);
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (faces ?? []).filter(f => (filter === 'all' || (filter === 'named') === !!f.name)
      && (!q || f.id.includes(q) || (f.name ?? '').toLowerCase().includes(q)));
  }, [faces, filter, query]);
  const liveSelection = [...selected].filter(id => byId.has(id));

  if (error && !faces) return <div className="notice"><p>{error}</p><button onClick={refresh}>Retry</button></div>;
  if (!faces) return <p className="notice">Loading faces…</p>;
  if (!configured) return <p className="notice">Face recognition hasn&apos;t started yet. Faces appear here once the face-watch service has seen someone.</p>;

  const camera = (id: string | null) => (id ? cameras[id] || id.replace('cam_', 'Camera ') : '—');
  const toggle = (id: string) => setSelected(s => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const named = faces.filter(f => f.name).length;

  const mergeSelection = () => {
    const chosen = liveSelection.map(id => byId.get(id)!);
    const into = chosen.reduce((a, b) => keeper(a, b));
    if (confirm(`Merge ${chosen.length} faces into ${label(into)}? Their photos and sightings move to ${label(into)}.`)) {
      run({ action: 'merge', ids: chosen.map(f => f.id).filter(id => id !== into.id), into: into.id });
    }
  };
  const forgetSelection = () => {
    if (confirm(`Delete ${liveSelection.length} face${liveSelection.length > 1 ? 's' : ''} and all their photos? If they're seen again they get a new id.`)) {
      run({ action: 'forget', ids: liveSelection });
    }
  };
  const forgetAll = () => {
    if (confirm(`Delete all ${faces.length} faces and every stored photo? This can't be undone.`)) run({ action: 'forget-all', confirm: 'all' });
  };

  return (
    <section className="faces">
      <p className="faces-summary">
        {faces.length} {faces.length === 1 ? 'person' : 'people'} recognised · {named} named
        {admin && faces.length > 0 && <button className="danger-link" onClick={forgetAll} disabled={busy}>Delete all faces…</button>}
      </p>
      {error && <p className="error-text" role="alert">{error}</p>}

      {pairs.length > 0 && (
        <section className="face-dupes" aria-labelledby="dupes-title">
          <h2 id="dupes-title">Possible duplicates <span className="muted">({pairs.length})</span></h2>
          <p className="hint">These ids look like the same person. Merge them, or mark them as different people.</p>
          <ul>
            {pairs.map(p => {
              const a = byId.get(p.a), b = byId.get(p.b);
              if (!a || !b) return null;
              const into = keeper(a, b), from = into === a ? b : a;
              return (
                <li key={p.a + p.b} className="face-dupe">
                  <FaceChip face={a} />
                  <span className="face-dupe-score">{Math.round(p.score * 100)}% alike</span>
                  <FaceChip face={b} />
                  {admin && (
                    <span className="face-dupe-actions">
                      <button onClick={() => run({ action: 'merge', ids: [from.id], into: into.id })} disabled={busy}>Same person: merge into {label(into)}</button>
                      <button onClick={() => run({ action: 'distinct', a: a.id, b: b.id })} disabled={busy}>Different people</button>
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}

      <div className="faces-toolbar">
        <input type="search" placeholder="Search name or id" value={query} onChange={e => setQuery(e.target.value)} aria-label="Search faces" />
        <div className="segmented" role="group" aria-label="Show">
          {(['all', 'unnamed', 'named'] as Filter[]).map(f => (
            <button key={f} className={filter === f ? 'active' : ''} aria-pressed={filter === f} onClick={() => setFilter(f)}>
              {f[0].toUpperCase() + f.slice(1)}
            </button>
          ))}
        </div>
        {admin && liveSelection.length > 0 && (
          <div className="faces-selection" role="group" aria-label="Selected faces">
            <span>{liveSelection.length} selected</span>
            <button onClick={mergeSelection} disabled={busy || liveSelection.length < 2}>Merge</button>
            <button className="danger" onClick={forgetSelection} disabled={busy}>Delete</button>
            <button onClick={() => setSelected(new Set())}>Clear</button>
          </div>
        )}
        {admin && shown.length > 0 && liveSelection.length === 0 && (
          <button onClick={() => setSelected(new Set(shown.map(f => f.id)))}>Select all shown</button>
        )}
      </div>

      {faces.length === 0 ? <p className="notice">No faces yet. People get an id here after the cameras see them clearly a few times.</p>
        : shown.length === 0 ? <p className="notice">No faces match.</p>
        : (
          <ul className="face-grid">
            {shown.map(f => (
              <FaceCard key={f.id} face={f} others={faces.filter(o => o.id !== f.id)} admin={admin} busy={busy} selected={selected.has(f.id)} onToggle={() => toggle(f.id)}
                open={open === f.id} onOpen={() => setOpen(open === f.id ? null : f.id)} cameraName={camera(f.lastCamera)} run={run} />
            ))}
          </ul>
        )}
    </section>
  );
}

function FaceChip({ face }: { face: Identity }) {
  return (
    <span className="face-chip">
      {face.keys[0] ? <img src={photoUrl(face.id, face.keys[0])} alt="" width={56} height={56} /> : <span className="face-blank" />}
      <span><strong>{label(face)}</strong>{face.name && <small>{face.id}</small>}<small>{face.sightings} sightings</small></span>
    </span>
  );
}

function FaceCard({ face, others, admin, busy, selected, onToggle, open, onOpen, cameraName, run }: {
  face: Identity; others: Identity[]; admin: boolean; busy: boolean; selected: boolean; onToggle: () => void;
  open: boolean; onOpen: () => void; cameraName: string; run: (body: FaceAction) => Promise<boolean>;
}) {
  const [name, setName] = useState(face.name ?? '');
  const [editing, setEditing] = useState(false);
  const [photos, setPhotos] = useState<Set<string>>(new Set());
  useEffect(() => { if (!editing) setName(face.name ?? ''); }, [face.name, editing]);

  const save = async () => {
    setEditing(false);
    if (name.trim() !== (face.name ?? '')) await run({ action: 'name', id: face.id, name: name.trim() });
  };
  const days = useMemo(() => byDay(face.keys), [face.keys]);
  const [anchor, setAnchor] = useState<string | null>(null);
  const [target, setTarget] = useState(''); // '' = a new person
  const [newName, setNewName] = useState('');
  useEffect(() => { if (target && !others.some(o => o.id === target)) setTarget(''); }, [others, target]);

  const selectKeys = (keys: string[], on: boolean) => setPhotos(s => {
    const n = new Set(s);
    for (const k of keys) { if (on) n.add(k); else n.delete(k); }
    return n;
  });
  const clickPhoto = (key: string, shift: boolean) => {
    const from = anchor ? face.keys.indexOf(anchor) : -1, to = face.keys.indexOf(key);
    if (shift && from >= 0 && to >= 0) selectKeys(face.keys.slice(Math.min(from, to), Math.max(from, to) + 1), !photos.has(key));
    else selectKeys([key], !photos.has(key));
    setAnchor(key);
  };
  const move = async () => {
    const into = others.find(o => o.id === target);
    const where = into ? label(into) : newName.trim() || 'a new person';
    if (!confirm(`Move ${photos.size} photo${photos.size > 1 ? 's' : ''} from ${label(face)} to ${where}?`)) return;
    const ok = await run(into ? { action: 'move', id: face.id, keys: [...photos], into: into.id } : { action: 'move', id: face.id, keys: [...photos], name: newName.trim() });
    if (ok) { setPhotos(new Set()); setNewName(''); setAnchor(null); }
  };
  const remove = async () => {
    if (!confirm(`Delete ${photos.size} photo${photos.size > 1 ? 's' : ''} from ${label(face)}?`)) return;
    if (await run({ action: 'forget-samples', id: face.id, keys: [...photos] })) { setPhotos(new Set()); setAnchor(null); }
  };

  return (
    <li className={`face-card${selected ? ' selected' : ''}`}>
      <div className="face-cover">
        {face.keys[0] ? <img src={photoUrl(face.id, face.keys[0])} alt={`Latest photo of ${label(face)}`} width={112} height={112} /> : <span className="face-blank" />}
        {admin && <input type="checkbox" className="face-select" checked={selected} onChange={onToggle} aria-label={`Select ${label(face)}`} />}
      </div>
      <div className="face-info">
        {admin ? (
          <form onSubmit={e => { e.preventDefault(); save(); }}>
            <input className="face-name" value={name} maxLength={40} placeholder="Add a name" aria-label={`Name for ${face.id}`}
              onFocus={() => setEditing(true)} onChange={e => setName(e.target.value)} onBlur={save} disabled={busy} />
          </form>
        ) : <strong className="face-name-text">{face.name || 'Unnamed'}</strong>}
        <span className="muted">{face.id}</span>
        <span className="muted">Seen {face.sightings}× · {ago(face.lastSeen)} · {cameraName}</span>
        <button className="link" onClick={onOpen} aria-expanded={open}>{open ? 'Hide photos' : `${face.samples} photo${face.samples === 1 ? '' : 's'}`}</button>
      </div>
      {open && (
        <div className="face-photos">
          {admin && face.keys.length > 0 && (
            <p className="hint">Select photos that aren&apos;t {label(face)} to move them to the right person or delete them. Shift-click selects a range.</p>
          )}
          {days.map(([day, keys]) => (
            <div key={day} className="face-photo-day">
              <div className="face-photo-day-head">
                <span className="muted">{day} · {keys.length}</span>
                {admin && (
                  <button className="link" onClick={() => selectKeys(keys, !keys.every(k => photos.has(k)))}>
                    {keys.every(k => photos.has(k)) ? 'Unselect' : 'Select'} these
                  </button>
                )}
              </div>
              <div className="face-photo-grid">
                {keys.map(key => (
                  <label key={key} className={`face-photo${photos.has(key) ? ' selected' : ''}`} title={when(key)}>
                    <img src={photoUrl(face.id, key)} alt="" width={72} height={72} loading="lazy" />
                    {admin && (
                      <input type="checkbox" checked={photos.has(key)} aria-label={`Select photo from ${when(key)}`}
                        onClick={e => clickPhoto(key, e.shiftKey)} onChange={() => { /* handled on click, for shift-ranges */ }} />
                    )}
                  </label>
                ))}
              </div>
            </div>
          ))}
          {admin && photos.size > 0 && (
            <div className="face-photo-actions" role="group" aria-label="Selected photos">
              <span>{photos.size} photo{photos.size > 1 ? 's' : ''} selected</span>
              <label className="face-move">
                Move to
                <select value={target} onChange={e => setTarget(e.target.value)} disabled={busy}>
                  <option value="">A new person</option>
                  {others.map(o => <option key={o.id} value={o.id}>{label(o)}{o.name ? ` (${o.id})` : ''}</option>)}
                </select>
              </label>
              {target === '' && (
                <input className="face-move-name" value={newName} maxLength={40} placeholder="Name (optional)" aria-label="Name for the new person"
                  onChange={e => setNewName(e.target.value)} disabled={busy} />
              )}
              <button disabled={busy} onClick={move}>Move</button>
              <button className="danger" disabled={busy} onClick={remove}>Delete</button>
              <button disabled={busy} onClick={() => setPhotos(new Set())}>Clear</button>
            </div>
          )}
        </div>
      )}
    </li>
  );
}

const dayFormat = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
const timeFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
function when(key: string) {
  const t = photoTime(key);
  return t ? timeFormat.format(t) : 'Enrolled photo';
}
// Photos (newest first) grouped by the day they were taken, so a wrong
// session's photos are easy to pick out together.
function byDay(keys: string[]): [string, string[]][] {
  const groups = new Map<string, string[]>();
  for (const key of keys) {
    const t = photoTime(key);
    const day = t ? dayFormat.format(t) : 'Enrolled photos';
    (groups.get(day) ?? groups.set(day, []).get(day)!).push(key);
  }
  return [...groups];
}
