/** Shared navigation and controls for the panel's separate Lit shadow roots. */
import { html, css } from "./lit-base.js";

const paths = {
  scenarios: "M5 8v8m14-8v2a2 2 0 0 1-2 2H5M2 5a3 3 0 1 0 6 0 3 3 0 1 0-6 0M16 5a3 3 0 1 0 6 0 3 3 0 1 0-6 0M2 19a3 3 0 1 0 6 0 3 3 0 1 0-6 0",
  listeners: "M10 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0M7.8 7.8a6 6 0 0 0 0 8.4m8.4 0a6 6 0 0 0 0-8.4M5 5a10 10 0 0 0 0 14m14 0a10 10 0 0 0 0-14",
  tts: "M3 9h4l5-4v14l-5-4H3zM16 9a5 5 0 0 1 0 6m3-9a9 9 0 0 1 0 12",
  ttc: "M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-9l-5 3v-3a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2zM8 8l3 3-3 3m5 0h3",
  voice: "M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4",
  home: "M3 10l9-7 9 7v9a2 2 0 0 1-2 2h-5v-7h-4v7H5a2 2 0 0 1-2-2z",
  search: "M3 10a7 7 0 1 0 14 0 7 7 0 1 0-14 0M15 15l6 6",
  plus: "M12 5v14M5 12h14",
  refresh: "M20 5v5h-5M4 19v-5h5M4.6 9a8 8 0 0 1 15-1l.4 2M4 14l.4 2a8 8 0 0 0 15-1",
  edit: "M4 15L16 3a2 2 0 0 1 3 0l2 2a2 2 0 0 1 0 3L9 20l-6 1zM14 5l5 5",
  play: "M7 4v16l13-8z",
  trash: "M3 6h18M9 6V3h6v3m-10 0 1 13a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2l1-13m-9 5v5m4-5v5",
  copy: "M8 8h12v13H8zM4 16H3V3h12v1",
  down: "M6 9l6 6 6-6",
};

export function icon(name) {
  return html`<svg aria-hidden="true" focusable="false" width="19" height="19"
    viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
    stroke-linecap="round" stroke-linejoin="round"><path d=${paths[name]}></path></svg>`;
}

// Manual activation. Arrow keys alone must never dispose a recording or a draft.
function moveFocus(event, vertical) {
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  const list = event.currentTarget;
  const tabs = [...list.querySelectorAll('[role="tab"]')];
  let index = tabs.indexOf(event.target);
  if (index < 0) return;
  const rtl = !vertical && getComputedStyle(list).direction === "rtl";
  if (event.key === "Home") index = 0;
  else if (event.key === "End") index = tabs.length - 1;
  else if (event.key === (vertical ? "ArrowDown" : "ArrowRight")) index += rtl ? -1 : 1;
  else if (event.key === (vertical ? "ArrowUp" : "ArrowLeft")) index += rtl ? 1 : -1;
  else return;
  event.preventDefault();
  const next = tabs[(index + tabs.length) % tabs.length];
  for (const tab of tabs) tab.tabIndex = tab === next ? 0 : -1;
  next.focus();
  next.scrollIntoView({ block: "nearest", inline: "nearest" });
}

function restoreTabStop(event) {
  const list = event.currentTarget;
  if (list.contains(event.relatedTarget)) return;
  for (const tab of list.querySelectorAll('[role="tab"]')) {
    tab.tabIndex = tab.getAttribute("aria-selected") === "true" ? 0 : -1;
  }
}

export function tabList({ id, label, tabs, active, select, vertical = false }) {
  return html`<nav class="sh-tabs" role="tablist" aria-label=${label}
    aria-orientation=${vertical ? "vertical" : "horizontal"}
    @keydown=${(event) => moveFocus(event, vertical)} @focusout=${restoreTabStop}>
    ${tabs.map((tab) => html`
      <button type="button" class="sh-tab" role="tab" id=${id + "-" + tab.id}
        aria-controls=${id} aria-selected=${tab.id === active} aria-label=${tab.label}
        tabindex=${tab.id === active ? 0 : -1}
        @click=${(event) => {
          event.currentTarget.scrollIntoView({ block: "nearest", inline: "nearest" });
          select(tab.id);
        }}>
        ${tab.icon ? icon(tab.icon) : ""}${tab.label}
        ${tab.count ? html`<span class="sh-count">${tab.count}</span>` : ""}
      </button>
    `)}
  </nav>`;
}

export function searchField(label, value, onInput, visible, total) {
  return html`<label class="sh-search">
    ${icon("search")}
    <input type="search" aria-label=${label} placeholder=${label}
      .value=${value} @input=${(event) => onInput(event.target.value)} />
    <span class="sh-count" aria-live="polite">${visible === total ? total : visible + " / " + total}</span>
  </label>`;
}

export const listStyles = css`
  :host { display: block; container-type: inline-size; }
  .toolbar { display: flex; align-items: center; gap: 12px; margin-bottom: 16px; }
  .sh-search {
    display: flex; align-items: center; flex: 1 1 150px; min-width: 0;
    background: var(--sh-surface); border: 1px solid var(--sh-line); border-radius: 8px;
    color: var(--sh-muted); gap: 8px; padding-inline: 12px; min-height: 40px;
  }
  .sh-search input { background: none; border: 0; min-width: 0; flex: 1; padding: 8px 0; color: var(--sh-ink); }
  .sh-search input::placeholder { color: var(--sh-muted); }
  .sh-search input:focus { outline: none; }
  .sh-search:focus-within { outline: 2px solid var(--sh-accent); outline-offset: 1px; }
  .sh-count { white-space: nowrap; }
  .sh-list, .empty {
    background: var(--sh-surface); border: 1px solid var(--sh-line); border-radius: var(--sh-radius);
  }
  .empty { color: var(--sh-muted); text-align: center; padding: 24px 12px; overflow-wrap: anywhere; }
  .empty pre { display: block; text-align: start; width: fit-content; max-width: 100%; margin: 12px auto 0; overflow-x: auto; }
  .item { display: flex; align-items: center; gap: 10px; padding: 14px 16px; }
  .item + .item { border-top: 1px solid var(--sh-line); }
  .item-body { flex: 1; min-width: 0; overflow-wrap: anywhere; }
  .item-title { font-weight: 600; font-size: 15px; }
  .item-detail { font-size: 14px; margin-top: 3px; }
  .item-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px;
    color: var(--sh-muted); font-size: 12px; margin-top: 5px; }
  .item-meta svg { height: 15px; width: 15px; margin-inline-end: 4px; }
  .status { font-size: 12px; color: var(--sh-muted); }
  .off { color: var(--error-color, #b3261e); }
  @container (max-width: 480px) {
    .item { padding: 12px; gap: 4px; }
    .sh-search { min-height: 44px; padding-inline: 10px; }
    .toolbar { gap: 8px; margin-bottom: 12px; }
  }
`;

export const monitorStyles = css`
  :host { display: block; }
  .section {
    background: var(--sh-surface); border: 1px solid var(--sh-line);
    border-radius: var(--sh-radius); padding: 16px;
  }
  .header, .toolbar, .btn-bar {
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0;
  }
  .header { justify-content: space-between; margin-bottom: 8px; }
  h2 { margin: 0; font-size: 16px; font-weight: 600; }
  select { max-width: 100%; }
  .hint { color: var(--sh-muted); font-size: 13px; margin-bottom: 10px; }
  .sh-action.danger { color: var(--error-color, #b3261e); }
  .sh-action.danger:enabled:hover {
    color: var(--error-color, #b3261e);
    background: color-mix(in srgb, currentColor 8%, transparent);
  }
  @media (max-width: 720px) { .section { padding: 12px; } }
`;

export const panelBase = css`
  :host {
    --sh-line: var(--divider-color, #d5dee4);
    --sh-ink: var(--primary-text-color, #18242e);
    --sh-muted: var(--secondary-text-color, #5a6975);
    --sh-surface: var(--card-background-color, #fff);
    --sh-color: var(--primary-color, #0079a8);
    --sh-accent: color-mix(in srgb, var(--sh-color) 68%, var(--sh-ink));
    --sh-hover: color-mix(in srgb, var(--sh-ink) 5%, transparent);
    --sh-tint: color-mix(in srgb, var(--sh-color) 10%, transparent);
    --sh-radius: var(--ha-card-border-radius, 12px);
    color: var(--sh-ink);
    font-size: 14px;
    line-height: 1.45;
    min-width: 0;
  }
  *, *::before, *::after { box-sizing: border-box; }
  svg { flex: none; vertical-align: middle; }
  button, input, select, textarea { font: inherit; color: inherit; }
  button, select, summary { cursor: pointer; }
  button:disabled, select:disabled { opacity: .55; cursor: not-allowed; }
  button:focus-visible, select:focus-visible, input:focus-visible, summary:focus-visible,
  textarea:focus-visible { outline: 2px solid var(--sh-accent); outline-offset: 2px; }
  .sh-action, .sh-icon, .sh-field {
    min-height: 40px;
    min-width: 0;
    border-radius: 8px;
    background: var(--sh-surface);
    border: 1px solid var(--sh-line);
    padding: 8px 12px;
  }
  .sh-action, .sh-icon {
    display: inline-flex; align-items: center; justify-content: center;
    font-weight: 500; gap: 7px;
  }
  .sh-icon {
    background: transparent; padding: 0; width: 40px;
    border-color: transparent; color: var(--sh-muted);
  }
  .sh-icon:hover:enabled, .sh-action:hover:enabled { color: var(--sh-accent); background: var(--sh-tint); }
  .sh-action.primary {
    background: var(--sh-accent); border-color: transparent;
    color: var(--primary-background-color, #fff);
  }
  .sh-action.primary:hover:enabled {
    color: var(--primary-background-color, #fff);
    background: color-mix(in srgb, var(--sh-accent) 82%, var(--sh-ink));
  }
  .sh-tabs {
    display: flex; gap: 24px; overflow-x: auto; scrollbar-width: none;
    border-block-end: 1px solid var(--sh-line); max-width: 100%;
  }
  .sh-tabs::-webkit-scrollbar { display: none; }
  .sh-tab {
    position: relative; flex: none;
    display: inline-flex; align-items: center; justify-content: center; gap: 8px;
    padding: 10px 2px; min-height: 46px; background: none; border: 0;
    font-size: 14px; font-weight: 500; color: var(--sh-muted);
    white-space: nowrap; scroll-margin-inline: 14px;
  }
  .sh-tab:focus-visible { outline-offset: -3px; border-radius: 5px; }
  .sh-tab:hover { color: var(--sh-ink); }
  .sh-tab[aria-selected="true"] { color: var(--sh-accent); }
  .sh-tab[aria-selected="true"]::after {
    content: ""; position: absolute; inset-inline: 0; inset-block-end: 0;
    height: 3px; background: currentColor; border-radius: 3px 3px 0 0;
  }
  .sh-count { font-size: 12px; font-variant-numeric: tabular-nums; color: var(--sh-muted); }
  .sh-tabs[aria-orientation="vertical"] {
    flex-direction: column; gap: 2px; overflow: visible;
    border-block-end: 0; border-inline-start: 1px solid var(--sh-line);
  }
  [aria-orientation="vertical"] .sh-tab {
    text-align: start; justify-content: flex-start; gap: 12px; white-space: normal;
    padding: 10px 14px; border-start-end-radius: 8px; border-end-end-radius: 8px;
    min-height: 44px;
  }
  [aria-orientation="vertical"] .sh-tab:hover { background: var(--sh-hover); }
  [aria-orientation="vertical"] .sh-tab[aria-selected="true"] { background: var(--sh-tint); }
  [aria-orientation="vertical"] .sh-tab[aria-selected="true"]::after {
    inset-block: 0; inset-inline: -1px auto; height: auto; width: 3px; border-radius: 3px;
  }
  [aria-orientation="vertical"] .sh-count { margin-inline-start: auto; }
  @media (max-width: 720px) {
    .sh-tabs {
      gap: 18px; max-width: none; padding-inline: 12px; margin-inline: -12px;
      mask-image: linear-gradient(to right, transparent, black 12px, black calc(100% - 12px), transparent);
    }
    .sh-action, .sh-icon, .sh-field { min-height: 44px; }
  }
  @media (forced-colors: active) {
    .sh-tab[aria-selected="true"] { text-decoration: underline; }
  }
`;
