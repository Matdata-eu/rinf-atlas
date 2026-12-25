// "About" dialog: what the app is, where the data comes from, credits and the
// project repository (bugs, feature requests, questions).
import { openHelp } from './help';
import { hasPrivacy, PRIVACY_URL } from './privacy';
import { h } from './state';
import { whatsNewLink } from './whats-new';

const REPO = ((import.meta.env.VITE_REPO_URL as string | undefined) ?? 'https://github.com/Matdata-eu/rinf-atlas').replace(/\/$/, '');

const SUPPORT = (import.meta.env.VITE_SUPPORT_URL as string | undefined) ?? 'https://matdata.eu';

let dlg: HTMLDialogElement | null = null;

const link = (href: string, text: string) => h('a', { href, target: '_blank', rel: 'noopener' }, text);

export function openAbout() {
  if (!dlg) {
    dlg = h('dialog', { class: 'datasets-dialog about-dialog', 'aria-label': 'About RINF Atlas' });
    const privacy = h('div', { hidden: true },
      h('h3', {}, 'Privacy'),
      h('p', {}, 'Read the ', link(PRIVACY_URL, 'privacy statement'), ' of this instance.'));
    hasPrivacy.then((ok) => { privacy.hidden = !ok; });
    dlg.addEventListener('click', (e) => { if (e.target === dlg) dlg!.close(); });
    dlg.append(
      h('div', { class: 'dlg-head' },
        h('h2', {}, 'About RINF Atlas'),
        h('button', { class: 'icon-btn', 'aria-label': 'Close', onclick: () => dlg?.close() }, '×')),
      h('div', { class: 'about-body' },
        h('p', {}, 'A map and faceted search over the EU Register of Infrastructure (RINF): every infrastructure element ',
          'published by the infrastructure managers, for PROD and UAT. Everything you see comes from a local copy ',
          'of ERA\'s data that is refreshed automatically when ERA publishes new datasets.'),
        h('p', {}, 'New here? Read the ', h('button', { class: 'link', type: 'button', onclick: () => { dlg?.close(); openHelp(); } }, 'short guide'), '.'),
        h('p', {}, whatsNewLink(() => dlg), ': what is new, improved and fixed in each release.'),
        h('h3', {}, 'Feedback'),
        h('p', {}, 'Found a bug, missing a feature or have a question? Open an issue on ',
          link(`${REPO}/issues/new/choose`, 'GitHub'), '. Source code and documentation: ', link(REPO, REPO.replace(/^https:\/\//, '')), '.'),
        h('p', { class: 'muted small' }, 'Wrong or missing infrastructure data comes from the infrastructure managers through ERA, ',
          'not from this application.'),
        h('h3', {}, 'Support the project'),
        h('p', {}, 'RINF Atlas and the tools next to it, such as ', link('https://github.com/Matdata-eu/shacl-report', 'shacl-report'),
          ', are free and open source. Need a feature built, a hosted instance of your own or help with integration? ',
          link(SUPPORT, 'Matdata'), ' offers this as paid work, which also funds these projects.'),
        privacy,
        h('h3', {}, 'Credits'),
        h('ul', { class: 'credits' },
          h('li', {}, 'Data: ', link('https://www.era.europa.eu/domains/registers/rinf_en', 'European Union Agency for Railways (ERA), RINF'),
            '. The infrastructure managers who submit it remain responsible for it, and ERA\'s ',
            link('https://www.era.europa.eu/system/files/2022-11/rinf_terms_of_use_en.pdf', 'RINF terms of use'),
            ' apply. This application is not affiliated with ERA.'),
          h('li', {}, 'Basemap: ', link('https://www.openstreetmap.org/copyright', '© OpenStreetMap contributors'),
            '; railway overlay: ', link('https://www.openrailwaymap.org/', 'OpenRailwayMap'), ' (CC-BY-SA)'),
          h('li', {}, 'Built with ', link('https://maplibre.org/', 'MapLibre GL JS'), ', ', link('https://visjs.github.io/vis-network/', 'vis-network'),
            ', ', link('https://github.com/Matdata-eu/tripletrail', 'TripleTrail'),
            ' and ', link('https://fastapi.tiangolo.com/', 'FastAPI')),
          h('li', {}, 'Made by ', link('https://matdata.eu', 'Matdata'), ' · the code has the MIT licence, which does not cover the data')),
        h('p', { class: 'muted small' }, `Version ${__APP_VERSION__}`)));
    document.body.append(dlg);
  }
  dlg.showModal();
}
