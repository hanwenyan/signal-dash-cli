'use strict';
{
  const $ = id => document.getElementById(id);
  const el = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children.filter(child => child));  // Text is always added as text, never as HTML.
    return node;
  };
  const NAMES = { today: 'Today', unread: 'Unread', saved: 'Saved' };
  const SWIPE = 84, FLICK = 36, REGRET = 24, EDGE = 24, PULL = 64, DEEP = 200, STALE = 60_000, TIMEOUT = 10_000, RETRY = 20_000;
  const lists = {};            // view name -> { top, rows, more, at, newer }
  const spots = {};            // view name -> how far down it was left
  const expanded = new Set(), busy = new Set();
  let view = 'today', counts = {}, order = [], reading = null, toastTimer = 0, lost = false, pulled = false;

  // This browser only: the look, the last Today list, your place in it, and marks the Mac has not confirmed yet.
  const stored = (key, value) => {
    try {
      if (value === undefined) return JSON.parse(localStorage.getItem('signal-dash:' + key));
      localStorage.setItem('signal-dash:' + key, JSON.stringify(value));
    } catch { return null; }
  };

  // ---- Talking to the Mac -------------------------------------------------
  const api = async (path, body) => {
    const response = await fetch(path, { signal: AbortSignal.timeout(TIMEOUT), ...body && {
      method: 'POST', keepalive: true, body: JSON.stringify(body), headers: { 'Content-Type': 'application/json', 'X-Signal-Dash': '1' },
    } });
    if (!response.ok) throw Object.assign(new Error('refused'), { status: response.status });
    return response.json();
  };

  const entries = name => lists[name] ? [...lists[name].top, ...lists[name].rows] : [];
  const visible = name => entries(name).filter(entry => name === 'unread' ? !entry.read : name !== 'saved' || entry.saved);
  const unreadIds = entry => entry.unread?.length ? entry.unread : [entry.id];  // With its other coverage.
  const clock = at => new Date(at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit',
    ...new Date(at).toDateString() !== new Date().toDateString() && { weekday: 'short' } });

  async function load(name, { more = false, replace = false } = {}) {
    if (busy.has(name)) return;
    busy.add(name);
    status();
    let ok = true;
    try {
      const old = lists[name];
      const data = await api(`api/view?name=${name}&start=${more ? visible(name).length : 0}`);
      for (const { kind, ids } of waiting) flag([...data.top, ...data.rows], kind, ids);
      const known = new Set(entries(name).flatMap(entry => [entry.id, ...entry.others.map(other => other.id)]));
      const fresh = data.rows.filter(entry => !known.has(entry.id));
      if (more) Object.assign(old, { rows: [...old.rows, ...fresh], more: data.more });
      else if (old && !replace && (name === view ? scrollY : spots[name] ?? 0) > DEEP) {
        // Someone reading further down keeps their place and decides when to see what is new.
        Object.assign(old, { at: Date.now(), newer: fresh.length + data.top.filter(entry => !known.has(entry.id)).length });
      } else lists[name] = { ...data, at: Date.now(), newer: 0 };
      if (!waiting.length || counts[name] === undefined) counts = data.counts;
      keepToday();
      lost = false;
    } catch {
      lost = true;
      ok = false;
    } finally {
      busy.delete(name);
    }
    notice();
    if (name === view) render();
    if (!ok) return;
    send();
    if (more) watchEnd();
    else for (const other of Object.keys(NAMES)) if (!lists[other]) return load(other);  // Ready before it is tapped.
  }
  const keepToday = () => lists.today && stored('today', { ...lists.today, counts });

  // ---- List ---------------------------------------------------------------
  function notice() {
    const text = !lost ? '' : 'Can’t reach your Mac. ' + (waiting.length ? 'Your marks are kept here and sent when it is back.'
      : lists[view] ? `Showing posts from ${clock(lists[view].at)}.` : 'Check that it is awake and that Tailscale is on.');
    $('notice').textContent = text;
    $('notice').hidden = !text;
  }

  function status() {
    const list = lists[view], total = counts[view] ?? 0;
    $('status').textContent = pulled ? 'Release to update' : !list ? (busy.has(view) ? 'Loading…' : '')
      : (view === 'saved' ? `${total} saved` : total ? `${total.toLocaleString()} unread` : 'All read')
        + (busy.has(view) ? ' · updating…' : ` · updated ${clock(list.at)}`);
  }

  function row(entry, top) {
    const face = el('button', { className: 'face', type: 'button' },
      el('span', { className: 'title', textContent: entry.title }),
      top && entry.summary && el('span', { className: 'summary', textContent: entry.summary }),
      el('span', { className: 'meta' }, el('span', { className: 'source', textContent: entry.source }), el('span', { className: 'age', textContent: entry.age }),
        top && entry.reason && el('span', { className: 'reason', textContent: entry.reason })));
    const node = el('div', { className: `row${top ? ' top' : ''}${entry.read ? ' read' : ''}${entry.saved ? ' saved' : ''}` },
      el('span', { className: 'hint right', textContent: entry.read ? 'Mark unread' : 'Mark read' }),
      el('span', { className: 'hint left', textContent: entry.saved ? 'Remove from saved' : 'Save' }), face);
    if (entry.others.length) {
      const open = expanded.has(entry.id);
      node.append(el('button', { className: 'more', type: 'button', ariaExpanded: String(open),
        textContent: open ? 'Hide other coverage' : `${entry.others.length} more on this story` }));
      if (open) node.append(coverage(entry.others));
    }
    return node;
  }

  const coverage = others => el('div', { className: 'others' }, ...others.map(other =>
    el('a', { href: safe(other.url), target: '_blank', rel: 'noopener noreferrer' }, other.title,
      el('small', { textContent: `${other.source} · ${other.age}` }))));
  const safe = url => /^https?:\/\//i.test(url) ? url : '#';

  // A row keeps its element until it looks different, so a reply from the Mac never takes away the one being swiped.
  const drawn = new Map();
  function rowFor(entry, top) {
    const key = `${view} ${entry.id}`;
    const face = JSON.stringify([top, entry.title, entry.summary, entry.reason, entry.source, entry.age, entry.read, entry.saved, entry.others, expanded.has(entry.id)]);
    let node = drawn.get(key);
    if (node?.drawnAs !== face) drawn.set(key, node = Object.assign(row(entry, top), { drawnAs: face }));
    node.entry = entry;
    return node;
  }
  const section = (name, text) => drawn.get(name) ?? drawn.set(name, el('h2', { className: 'section', textContent: text })).get(name);
  const more = el('button', { className: 'more end', type: 'button', onclick: () => load(view, lists[view] ? { more: true } : {}) });

  function render() {
    const list = lists[view], shown = visible(view), feed = $('feed');
    $('heading').textContent = NAMES[view];
    status();
    for (const tab of document.querySelectorAll('nav button')) {
      tab.querySelector('span').textContent = counts[tab.dataset.view]?.toLocaleString() ?? '';
      if (tab.dataset.view === view) tab.ariaCurrent = 'page'; else tab.removeAttribute('aria-current');
    }
    const top = shown.filter(entry => list.top.includes(entry)), rest = shown.filter(entry => !list.top.includes(entry));
    const nodes = [];
    if (top.length) nodes.push(section('top', 'Top stories'), ...top.map(entry => rowFor(entry, true)));
    if (top.length && rest.length) nodes.push(section('rest', 'Everything else today'));
    nodes.push(...rest.map(entry => rowFor(entry, false)));
    if (list && !shown.length) nodes.push(el('p', { className: 'empty', textContent: view === 'saved' ? 'Swipe a post left to save it.' : 'Nothing unread.' }));
    more.textContent = list ? 'Show more' : 'Try again';
    if (list ? list.more : lost) nodes.push(more);
    const keep = new Set(nodes);
    for (const node of [...feed.children]) if (!keep.has(node)) node.remove();
    let at = feed.firstChild;
    for (const node of nodes) node === at ? at = at.nextSibling : feed.insertBefore(node, at);
    for (const [key, node] of drawn) if (!keep.has(node)) drawn.delete(key);
    order = shown;
    $('newer').hidden = !list?.newer;
    $('newer').textContent = `Show ${list?.newer} new`;
    showCaught();
  }
  const nearEnd = new IntersectionObserver(found => {
    if (!lost && found.some(item => item.isIntersecting)) load(view, { more: true });
  }, { rootMargin: '1400px' });
  const watchEnd = () => { nearEnd.unobserve(more); nearEnd.observe(more); };

  function seen() {
    const limit = document.querySelector('nav').getBoundingClientRect().top;
    return [...document.querySelectorAll('.row')].filter(node => !node.entry.read && node.getBoundingClientRect().bottom <= limit).map(node => node.entry);
  }
  function showCaught() {
    const above = view !== 'saved' && scrollY > 160 ? seen() : [];
    $('caught').hidden = above.length < 3 || !$('toast').hidden;
    $('caught').textContent = `Mark ${above.length} above read`;
  }

  function show(name) {
    if (name === view && lists[name]) {  // The open tab again: to the top, with the latest.
      scrollTo({ top: 0, behavior: calmMotion.matches ? 'auto' : 'smooth' });
      return load(name, { replace: true });
    }
    spots[view] = scrollY;
    view = name;
    try { history.replaceState(null, '', '#' + name); } catch { /* A preview frame may refuse. */ }
    notice();
    render();
    scrollTo(0, spots[name] ?? 0);
    watchEnd();
    load(name);
  }
  const calmMotion = matchMedia('(prefers-reduced-motion: reduce)');

  // ---- Marks --------------------------------------------------------------
  const OPPOSITE = { read: 'unread', unread: 'read', save: 'unsave', unsave: 'save' };
  const DONE = { read: ['Marked read', n => `Marked ${n} read`], unread: ['Marked unread', n => `Marked ${n} unread`],
    save: ['Saved', n => `Saved ${n}`], unsave: ['Removed from saved', n => `Removed ${n} from saved`] };
  let waiting = stored('marks') ?? [], sending = false, last = null;

  function flag(rows, kind, ids) {
    const name = kind === 'read' || kind === 'unread' ? 'read' : 'saved', value = kind === 'read' || kind === 'save';
    const changed = new Set(ids);
    for (const entry of rows) if (changed.has(entry.id) || entry.unread?.length && entry.unread.every(id => changed.has(id))) entry[name] = value;
  }
  function tally(kind, ids) {  // Until the Mac answers with the exact numbers.
    const step = kind === 'read' || kind === 'unsave' ? -1 : 1, today = new Set(entries('today').flatMap(entry => [entry.id, ...unreadIds(entry)]));
    const add = (name, number) => { if (counts[name] !== undefined) counts[name] = Math.max(0, counts[name] + step * number); };
    if (kind === 'save' || kind === 'unsave') add('saved', ids.length);
    else { add('unread', ids.length); add('today', ids.filter(id => today.has(id)).length); }
  }

  function mark(kind, changed, { quiet = false, ids = null } = {}) {
    if (!changed.length) return;
    // Reading a story clears its other coverage too, and Undo restores exactly those.
    ids ??= kind === 'read' ? changed.flatMap(unreadIds) : changed.map(entry => entry.id);
    flag([...changed, ...Object.keys(lists).flatMap(entries)], kind, ids);
    tally(kind, ids);
    for (let start = 0; start < ids.length; start += 500) waiting.push({ kind, ids: ids.slice(start, start + 500) });
    stored('marks', waiting);
    keepToday();
    render();
    if (!quiet) {
      // Several quick swipes share one Undo.
      const all = !$('toast').hidden && last?.kind === kind ? { kind, changed: [...last.changed, ...changed], ids: [...last.ids, ...ids] } : { kind, changed, ids };
      toast(all.changed.length > 1 ? DONE[kind][1](all.changed.length) : DONE[kind][0],
        () => mark(OPPOSITE[kind], all.changed, { quiet: true, ids: all.ids }));
      last = all;
    }
    send();
  }

  // Marks wait here, in order, until the Mac confirms them. Sending one twice changes nothing.
  async function send() {
    if (sending || !waiting.length) return;
    sending = true;
    try {
      while (waiting.length) {
        const [first] = waiting;
        const result = await api('api/mark', { kind: first.kind, ids: first.ids }).catch(async error => {
          if (!error.status || error.status >= 500) throw error;
          // The Mac has restarted since and no longer knows these posts. Showing them again teaches it.
          await api(`api/view?name=${view}&start=0`);
          return api('api/mark', { kind: first.kind, ids: first.ids }).catch(again => {
            if (!again.status || again.status >= 500) throw again;
            toast('That list was out of date. Try again.');
            setTimeout(() => load(view, { replace: true }));
            return {};
          });
        });
        waiting.shift();
        stored('marks', waiting);
        if (!waiting.length && result.saved) counts = result.counts;
      }
      lost = false;
    } catch {
      lost = true;
      if (last && !$('toast').hidden) $('toast').firstElementChild.textContent += '. Your Mac gets this when it is back.';
    } finally {
      sending = false;
    }
    notice();
    keepToday();
    render();
  }

  function toast(text, undo) {
    clearTimeout(toastTimer);
    last = null;
    const [label, button] = $('toast').children;
    label.textContent = text;
    button.hidden = !undo;
    button.onclick = () => { hideToast(); undo(); };
    $('toast').hidden = false;
    $('caught').hidden = true;
    toastTimer = setTimeout(hideToast, 5000);
  }
  function hideToast() {
    clearTimeout(toastTimer);
    last = null;
    $('toast').hidden = true;
    showCaught();
  }

  // ---- Sideways swipes ----------------------------------------------------
  let swiped = false;
  // Pick what to move, follow the finger, then finish. Up and down stay with the page.
  function sideways(area, pick, follow, finish) {
    let drag = null;
    const regretted = () => Math.abs(drag.far) - Math.abs(drag.dx) > REGRET;  // Pulled back before letting go.
    area.addEventListener('pointerdown', event => {
      swiped = false;
      const what = event.isPrimary && !event.button && pick(event);
      drag = what ? { what, x: event.clientX, y: event.clientY, id: event.pointerId, at: event.timeStamp, dx: 0, far: 0, speed: 0, on: false } : null;
    });
    area.addEventListener('pointermove', event => {
      if (event.pointerId !== drag?.id) return;
      const dx = event.clientX - drag.x, dy = event.clientY - drag.y, spent = event.timeStamp - drag.at;
      if (!drag.on) {
        if (Math.abs(dy) > 10 && Math.abs(dy) > Math.abs(dx) || !getSelection().isCollapsed) { drag = null; return; }
        if (Math.abs(dx) < 10) return;
        drag.on = swiped = true;
        area.setPointerCapture(event.pointerId);
      }
      if (spent > 0) drag.speed = .6 * (dx - drag.dx) / spent + .4 * drag.speed;
      drag.far = dx * drag.far > 0 && Math.abs(drag.far) > Math.abs(dx) ? drag.far : dx;
      Object.assign(drag, { dx, at: event.timeStamp });
      follow(drag.what, dx, Math.abs(dx) >= SWIPE && !regretted());
    });
    const release = event => {
      if (event.pointerId !== drag?.id) return;
      const { what, dx, speed, on } = drag;
      // Far enough, or a short quick flick.
      const go = event.type === 'pointerup' && !regretted() && (Math.abs(dx) >= SWIPE || Math.abs(dx) >= FLICK && Math.sign(dx) * speed > .5);
      drag = null;
      if (on) finish(what, dx, go);
    };
    area.addEventListener('pointerup', release);
    area.addEventListener('pointercancel', release);
    area.addEventListener('click', event => {
      if (swiped) { swiped = false; event.preventDefault(); event.stopPropagation(); }
    }, true);
  }

  // Rows: right marks read, left saves.
  sideways($('feed'), event => {
    let node = event.target.closest('.more, .others') ? null : event.target.closest('.row');
    while (node?.leaving) node = node.nextElementSibling;  // The next row is already sliding under the finger.
    return event.clientX >= EDGE && node?.entry && node;   // The first pixels belong to the phone's own gestures.
  }, (node, dx, armed) => {
    node.classList.toggle('swiping-right', dx > 0);
    node.classList.toggle('swiping-left', dx < 0);
    node.classList.toggle('armed', armed);
    node.querySelector('.face').style.transform = `translateX(${dx}px)`;
  }, (node, dx, go) => {
    const { entry } = node, face = node.querySelector('.face');
    const kind = dx > 0 ? (entry.read ? 'unread' : 'read') : (entry.saved ? 'unsave' : 'save');
    node.classList.add('settle', ...go ? ['armed'] : []);
    if (go && (view === 'unread' && kind === 'read' || view === 'saved' && kind === 'unsave')) {
      node.leaving = true;
      node.style.height = `${node.offsetHeight}px`;
      face.style.transform = `translateX(${Math.sign(dx) * 100}%)`;
      setTimeout(() => { node.style.height = 0; }, 80);
      setTimeout(() => mark(kind, [entry]), 230);
      return;
    }
    face.style.transform = '';
    setTimeout(() => {
      node.classList.remove('settle', 'armed', 'swiping-right', 'swiping-left');
      if (go) mark(kind, [entry]);
    }, 180);
  });
  $('feed').addEventListener('click', event => {
    const node = event.target.closest('.row');
    if (!node) return;
    if (event.target.closest('.more')) {
      expanded.has(node.entry.id) ? expanded.delete(node.entry.id) : expanded.add(node.entry.id);
      render();
    } else if (event.target.closest('.face')) open(node.entry);
  });

  // ---- Reading ------------------------------------------------------------
  let trail = [];  // The list as it was when reading began, so Next keeps its place.

  function open(entry, { next = false } = {}) {
    if (!next) {
      trail = [...order];
      for (const part of BEHIND) $(part).inert = true;
      try { history.pushState({ reading: true }, '', '#post'); } catch { /* Back button still works. */ }
    }
    reading = entry;
    $('reader').hidden = false;
    document.body.style.overflow = 'hidden';
    $('page').scrollTop = 0;
    $('reader').focus({ preventScroll: true });
    if (!$('toast').hidden) hideToast();
    draw(entry, entry);
    if (entry.text === undefined) {  // Too long to have come with the list.
      api(`api/post?id=${encodeURIComponent(entry.id)}`).then(
        post => reading === entry && draw(entry, post),
        () => reading === entry && draw(entry, { ...entry, text: entry.summary, offline: true }));
    }
    if (!entry.read) mark('read', [entry], { quiet: true });
    buttons();
    const list = lists[view], ahead = trail.length - trail.findIndex(other => other.id === entry.id);
    if (ahead < 6 && list?.more) load(view, { more: true }).then(() => {
      const known = new Set(trail.map(other => other.id));
      trail.push(...entries(view).filter(other => !known.has(other.id)));
      buttons();
    });
  }
  const BEHIND = ['list', 'tabs'];  // Out of reach while a post covers them.

  const host = url => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return 'the web'; } };
  const link = (url, text) => el('a', { href: safe(url), target: '_blank', rel: 'noopener noreferrer', textContent: text });

  function draw(entry, post) {
    const body = el('div', { className: 'body' });
    for (const part of (post?.text ?? '').split(/\n+/)) if (part.trim()) body.append(el('p', { textContent: part.trim() }));
    if (post?.offline) body.append(el('p', { textContent: 'The full text is on your Mac, which can’t be reached right now.' }));
    $('post').replaceChildren(
      el('p', { className: 'from', textContent: `${entry.source} · ${entry.age}` }),
      el('h2', { textContent: entry.title }),
      ...(post?.notes ? [el('p', { className: 'notes', textContent: post.notes })] : []),
      ...(body.childNodes.length ? [body] : []),
      ...(post?.images ?? []).map(url => {
        const image = el('img', { src: url, alt: '', loading: 'lazy', referrerPolicy: 'no-referrer' });
        image.onerror = () => image.remove();
        return image;
      }),
      ...(entry.others.length ? [el('h3', { textContent: 'More on this story' }), coverage(entry.others)] : []));
    $('links').replaceChildren(...[entry.url && link(entry.url, `Open ${host(entry.url)}`),
      post.discussion && link(post.discussion, host(post.discussion) === 'techmeme.com' ? 'Techmeme' : 'Comments')].filter(Boolean));
  }

  const upcoming = () => trail.slice(trail.findIndex(entry => entry.id === reading.id) + 1).find(entry => !entry.read);
  function buttons() {
    if (!reading) return;
    $('save').textContent = reading.saved ? 'Saved' : 'Save';
    $('save').ariaPressed = String(reading.saved);
    $('unread').textContent = reading.read ? 'Mark unread' : 'Mark read';
    $('next').textContent = upcoming() ? 'Next' : 'Done';
  }
  function close() {
    if (!reading) return;
    reading = null;
    $('reader').hidden = true;
    for (const part of BEHIND) $(part).inert = false;
    document.body.style.overflow = '';
    render();
  }
  const leave = () => { if (history.state?.reading) history.back(); else close(); };
  addEventListener('popstate', close);
  $('back').onclick = leave;
  // The open post: right goes back, from anywhere on it.
  sideways($('page'), () => reading, (_, dx) => { $('reader').style.transform = `translateX(${Math.max(0, dx)}px)`; }, (_, dx, go) => {
    const back = go && dx > 0, reader = $('reader');
    reader.classList.add('settle');
    reader.style.transform = back ? 'translateX(100%)' : '';
    setTimeout(() => {
      reader.classList.remove('settle');
      if (back) { leave(); close(); }
      reader.style.transform = '';
    }, 180);
  });
  $('save').onclick = () => { mark(reading.saved ? 'unsave' : 'save', [reading], { quiet: true }); buttons(); };
  $('unread').onclick = () => { mark(reading.read ? 'unread' : 'read', [reading], { quiet: true }); buttons(); };
  $('next').onclick = () => { const next = upcoming(); next ? open(next, { next: true }) : leave(); };

  // ---- Look and start -----------------------------------------------------
  function look(name) {
    document.documentElement.dataset.look = name;
    for (const button of document.querySelectorAll('#looks button')) button.ariaChecked = String(button.dataset.look === name);
    const bar = document.querySelector('meta[name="theme-color"]');
    if (bar) bar.content = getComputedStyle(document.body).backgroundColor;
    $('clock').replaceWith($('clock').cloneNode());  // iOS reads its colour only when it is new.
  }
  $('look').onclick = () => {
    $('looks').hidden = !$('looks').hidden;
    $('look').ariaExpanded = String(!$('looks').hidden);
  };
  $('looks').onclick = event => {
    const name = event.target.dataset.look;
    if (name) { look(name); stored('look', name); showCaught(); }
  };
  document.querySelector('nav').onclick = event => {
    const tab = event.target.closest('button');
    if (tab) show(tab.dataset.view);
  };
  $('caught').onclick = () => {
    const above = seen(), leaves = view === 'unread';
    mark('read', above);
    if (leaves) scrollTo(0, 0);
  };
  let ticking = false;
  addEventListener('scroll', () => {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(() => { ticking = false; showCaught(); });
  }, { passive: true });
  $('newer').onclick = () => { scrollTo(0, 0); load(view, { replace: true }); };

  // Pull down past the top to update. The Home Screen app has no reload button.
  addEventListener('touchmove', () => {
    const now = !reading && scrollY < -PULL;
    if (now !== pulled) { pulled = now; status(); }
  }, { passive: true });
  addEventListener('touchend', () => {
    if (!pulled) return;
    pulled = false;
    load(view, { replace: true });
    status();
  }, { passive: true });

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stored('place', { view, y: scrollY, at: Date.now() });
    else if (lost || !reading && Date.now() - (lists[view]?.at ?? 0) > STALE) load(view);
  });
  addEventListener('online', () => load(view));
  setInterval(() => { if (lost && !document.hidden) load(view); }, RETRY);
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => look(document.documentElement.dataset.look));

  look(document.documentElement.dataset.look);
  if ('serviceWorker' in navigator && isSecureContext) navigator.serviceWorker.register('offline.js').catch(() => {});
  // Straight to the last Today list, then the latest. iOS closes apps in the background, so return to the same place.
  const today = stored('today'), place = stored('place'), asked = location.hash.slice(1);
  if (today?.rows) { lists.today = today; counts = today.counts ?? {}; }
  const back = place && Date.now() - place.at < 30 * 60_000 ? place : null;
  if (back) spots[back.view] = back.y;
  view = asked in NAMES ? asked : back?.view in NAMES ? back.view : 'today';
  render();
  if (lists[view]) scrollTo(0, spots[view] ?? 0);
  watchEnd();
  load(view);
}
