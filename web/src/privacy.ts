// Optional privacy statement supplied by whoever deploys this instance: a page
// mounted at site/privacy.html (see docs/privacy.md). Linked from the map
// attribution and the About dialog only when it exists.
export const PRIVACY_URL = '/site/privacy.html';

// Asks nginx (web/nginx.conf) rather than probing the page itself, so instances without a
// statement get no 404 in the console. Accept: text/plain keeps the Vite dev server from
// answering with index.html.
export const hasPrivacy: Promise<boolean> = fetch('/site/privacy.status', { cache: 'no-cache', headers: { Accept: 'text/plain' } })
  .then((r) => (r.ok ? r.text() : 'no'))
  .then((t) => t.trim() === 'yes')
  .catch(() => false);
