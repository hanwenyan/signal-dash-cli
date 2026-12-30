'use strict';
// Runs before the first paint, so the page never flashes the other look.
try {
  if (JSON.parse(localStorage.getItem('signal-dash:look')) === 'terminal') document.documentElement.dataset.look = 'terminal';
} catch { /* Private browsing: the calm look. */ }
