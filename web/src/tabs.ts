// The keys of the ARIA tabs pattern (https://www.w3.org/WAI/ARIA/apg/patterns/tabs/): one stop in the
// Tab order, and the arrow keys, Home and End open another tab.

/** Marks which tab is open: the others leave the Tab order. */
export function markTab(tab: HTMLElement, open: boolean) {
  tab.setAttribute('aria-selected', String(open));
  tab.tabIndex = open ? 0 : -1;
}

/** Adds the keys to a `tablist`. */
export function tabKeys(list: HTMLElement) {
  list.addEventListener('keydown', (e) => {
    const tabs = [...list.querySelectorAll<HTMLElement>('[role="tab"]')];
    const i = tabs.indexOf(e.target as HTMLElement);
    const to = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
    if (i < 0 || to === undefined || e.altKey || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    const tab = tabs[(to + tabs.length) % tabs.length];
    tab.focus();
    tab.click();
  });
}
