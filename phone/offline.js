'use strict';
// Keeps the page itself, never posts, so the app opens at once, even while the Mac is asleep.
// A sleeping Mac does not refuse a request, it never answers. So the kept copy comes first,
// and a newer one is fetched afterwards for the next time the app opens.
const SHELL = ['./', 'look.js', 'app.js', 'style.css', 'icon.png', 'app.webmanifest'];
const keep = () => caches.open('shell').then(cache => cache.addAll(SHELL.map(path => new Request(path, { cache: 'no-cache' }))));
addEventListener('install', event => event.waitUntil(keep().then(() => skipWaiting())));
addEventListener('activate', event => event.waitUntil(clients.claim()));
addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== location.origin || url.pathname.includes('/api/')) return;
  event.respondWith(caches.match(event.request).then(kept => kept ?? fetch(event.request)));
  // All files change together, and only once this page has loaded its own.
  if (event.request.mode === 'navigate') event.waitUntil(new Promise(done => setTimeout(done, 3000)).then(keep).catch(() => {}));
});
