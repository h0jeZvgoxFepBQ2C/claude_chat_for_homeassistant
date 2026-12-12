/**
 * Claude Chat panel — vanilla JS custom element, no build step.
 * Markdown rendering uses marked.min.js (vendored alongside this file).
 */

import "./marked.min.js";

// Bumped (v2) when the default model changed to Opus 5.5 so earlier picks
// don't silently keep the old model; the user re-picks via the ⋮ menu.
const MODEL_STORAGE_KEY = "claude_chat:model:v2";
const EFFORT_STORAGE_KEY = "claude_chat:effort";
const EFFORT_LABELS = { low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max" };

const STYLES = `
  :host {
    display: flex;
    /* Not height:100% — since HA 2026.11 the ha-panel-custom wrapper has
       height:auto, so 100% resolved to the content height, the whole page
       scrolled instead of .messages, and autoscroll was a no-op. The panel
       is full-screen anyway (own header), so pin it to the viewport. */
    height: 100vh;
    height: 100dvh;
    width: 100%;
    background: var(--primary-background-color);
    color: var(--primary-text-color);
    font-family: var(--paper-font-body1_-_font-family, "Roboto", sans-serif);
  }

  /* ===== Layout =====
     Desktop: chat list on the left, chat on the right.
     Phone (HA's "narrow"): list and chat are separate pages with a back
     button, like HA's settings pages. */
  .page { flex: 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; overflow: hidden; position: relative; }
  :host(:not([narrow])) .list-page { flex: 0 0 320px; border-right: 1px solid var(--divider-color); }
  :host(:not([narrow])) #back,
  :host(:not([narrow])) .session-chevron { display: none; }
  :host([narrow][data-view="list"]) .main { display: none; }
  :host([narrow][data-view="chat"]) .list-page { display: none; }
  .session-row.active { background: color-mix(in srgb, var(--primary-color) 14%, transparent); }
  .toolbar {
    height: 56px; flex-shrink: 0; display: flex; align-items: center; gap: 4px;
    padding: 0 8px; border-bottom: 1px solid var(--divider-color);
    background: var(--app-header-background-color, var(--card-background-color));
    color: var(--app-header-text-color, var(--primary-text-color));
  }
  .icon-btn {
    width: 48px; height: 48px; border-radius: 50%; border: none; flex-shrink: 0;
    background: transparent; color: inherit; cursor: pointer;
    display: grid; place-items: center; padding: 0;
  }
  .icon-btn:hover { background: rgba(127,127,127,0.15); }
  .icon-btn svg { width: 24px; height: 24px; fill: currentColor; }
  .toolbar-title { flex: 1; min-width: 0; padding-left: 8px; font-size: 20px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .toolbar-title small { display: block; font-size: 12px; line-height: 1.2; color: var(--secondary-text-color); }
  .toolbar-title.two-line { font-size: 17px; line-height: 1.3; }
  .toolbar-search { flex: 1; min-width: 0; font-size: 16px; border: none; background: none; color: inherit; outline: none; padding: 0 4px; }
  .list-scroll { flex: 1; overflow-y: auto; padding-bottom: 96px; }
  .list-group { padding: 18px 16px 6px; font-size: 14px; font-weight: 500; color: var(--secondary-text-color); }
  .list-divider { height: 8px; border-top: 1px solid var(--divider-color); margin-top: 8px; }
  .session-row {
    display: flex; align-items: center; gap: 16px; width: 100%; padding: 12px 16px;
    border: none; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer;
  }
  .session-row:hover { background: rgba(127,127,127,0.1); }
  .session-avatar {
    width: 40px; height: 40px; border-radius: 50%; flex-shrink: 0;
    display: grid; place-items: center; color: white; background: var(--primary-color);
  }
  .session-avatar svg { width: 22px; height: 22px; fill: currentColor; }
  .session-text { flex: 1; min-width: 0; }
  .session-title { font-size: 16px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .session-meta { font-size: 14px; color: var(--secondary-text-color); }
  .session-badge {
    font-size: 12px; font-weight: 500; white-space: nowrap; padding: 1px 8px; border-radius: 10px;
    color: var(--warning-color, #ff9800); border: 1px solid currentColor;
  }
  .session-chevron { color: var(--secondary-text-color); font-size: 20px; }
  /* Trash only takes room on hover (always shown on touch screens). */
  .session-row .session-delete { width: 40px; height: 40px; color: var(--secondary-text-color); display: none; }
  .session-row:hover .session-delete, .session-row:focus-within .session-delete { display: grid; }
  .session-row .session-delete:hover { color: var(--error-color, #db4437); }
  @media (hover: none) { .session-row .session-delete { display: grid; } }
  .session-meta { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .session-badge { flex-shrink: 0; }
  .overflow-menu button[disabled] { opacity: 0.5; cursor: default; }
  .toolbar { position: relative; }
  .list-empty { padding: 48px 16px; text-align: center; color: var(--secondary-text-color); }
  .list-notice { margin: 12px 16px 0; padding: 10px 12px; border-radius: 8px; font-size: 14px; background: var(--secondary-background-color); color: var(--secondary-text-color); }
  :host([data-no-chat]) .composer-row,
  :host([data-no-chat]) #attachments,
  :host([data-no-chat]) #new-chat,
  :host([data-no-chat]) .user-actions { display: none; }
  .fab {
    position: absolute; right: 16px; bottom: calc(16px + env(safe-area-inset-bottom, 0px));
    height: 56px; padding: 0 20px 0 16px; border-radius: 16px; border: none; cursor: pointer;
    background: var(--primary-color); color: var(--text-primary-color, white);
    font: 500 15px var(--paper-font-body1_-_font-family, "Roboto", sans-serif);
    display: flex; align-items: center; gap: 10px; box-shadow: 0 3px 8px rgba(0,0,0,0.3);
  }
  .fab svg { width: 22px; height: 22px; fill: currentColor; }
  .overflow-menu {
    position: absolute; top: 52px; right: 8px; z-index: 10; min-width: 240px; padding: 6px 0;
    max-height: min(560px, calc(100dvh - 72px)); overflow-y: auto;
    background: var(--card-background-color); border: 1px solid var(--divider-color);
    border-radius: 8px; box-shadow: 0 6px 20px rgba(0,0,0,0.25);
  }
  .overflow-menu[hidden] { display: none; }
  .overflow-menu button {
    display: flex; align-items: center; gap: 12px; width: 100%; padding: 10px 16px;
    border: none; background: none; color: var(--primary-text-color); font: inherit; font-size: 15px;
    text-align: left; cursor: pointer;
  }
  .overflow-menu button:hover { background: rgba(127,127,127,0.12); }
  .overflow-menu .menu-label { padding: 8px 16px 4px; font-size: 12px; color: var(--secondary-text-color); }
  .overflow-menu .check { width: 18px; color: var(--primary-color); }
  .overflow-menu .sep { height: 1px; background: var(--divider-color); margin: 6px 0; }
  .overflow-menu .danger { color: var(--error-color, #db4437); }
  button.primary {
    background: var(--primary-color);
    color: white;
    border: none;
    padding: 8px 12px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 13px;
  }
  button.primary:hover { opacity: 0.9; }

  /* ===== Main column ===== */
  .main { flex: 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; overflow: hidden; }
  /* ===== Messages ===== */
  .messages {
    flex: 1;
    /* Without min-height:0 a flex item refuses to shrink below its content,
       so .messages grew to the full chat height and the PAGE scrolled
       instead — which made every scrollTop-based autoscroll a no-op. */
    min-height: 0;
    overflow-y: auto;
    padding: 24px;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  .empty-state {
    margin: auto;
    text-align: center;
    color: var(--secondary-text-color);
    max-width: 460px;
    line-height: 1.6;
  }
  .empty-state h2 { font-weight: 400; margin-bottom: 8px; }
  .empty-state .examples {
    margin-top: 16px;
    display: grid;
    gap: 8px;
  }
  .empty-state .example {
    background: var(--secondary-background-color);
    padding: 10px 14px;
    border-radius: 8px;
    cursor: pointer;
    text-align: left;
    border: 1px solid var(--divider-color);
  }
  .empty-state .example:hover { border-color: var(--primary-color); }

  .message-row {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .message-row.user { align-items: flex-end; }
  .message-row.assistant { align-items: flex-start; }

  .message {
    max-width: 80%;
    padding: 12px 16px;
    border-radius: 12px;
    line-height: 1.55;
    word-wrap: break-word;
  }
  .message.user {
    background: var(--primary-color);
    color: white;
    white-space: pre-wrap;
  }
  .message.assistant {
    background: var(--secondary-background-color);
  }
  /* Tables need the room; they still scroll if even that isn't enough. */
  .message.assistant:has(table) { max-width: 100%; }
  /* Markdown styles inside assistant bubbles */
  .message.assistant > *:first-child { margin-top: 0; }
  .message.assistant > *:last-child { margin-bottom: 0; }
  .message.assistant p { margin: 0 0 8px; }
  .message.assistant h1, .message.assistant h2, .message.assistant h3 {
    margin: 12px 0 6px; font-weight: 600;
  }
  .message.assistant h1 { font-size: 18px; }
  .message.assistant h2 { font-size: 16px; }
  .message.assistant h3 { font-size: 14px; }
  .message.assistant ul, .message.assistant ol { margin: 4px 0 8px; padding-left: 22px; }
  .message.assistant li { margin: 2px 0; }
  .message.assistant code {
    background: rgba(0,0,0,0.2);
    padding: 1px 5px;
    border-radius: 3px;
    font-family: var(--code-font-family, monospace);
    font-size: 0.9em;
  }
  .message.assistant pre {
    background: var(--code-editor-background-color, rgba(0,0,0,0.3));
    color: var(--primary-text-color);
    padding: 10px 12px;
    border-radius: 6px;
    overflow-x: auto;
    font-size: 12px;
    margin: 8px 0;
  }
  .message.assistant pre code { background: none; padding: 0; }
  .message.assistant table {
    border-collapse: collapse;
    margin: 8px 0;
    font-size: 13px;
    /* Wide tables (long entity ids) scroll inside the bubble instead of
       sticking out of it. */
    display: block;
    max-width: 100%;
    overflow-x: auto;
  }
  .message.assistant th, .message.assistant td {
    border: 1px solid var(--divider-color);
    padding: 6px 10px;
    text-align: left;
  }
  .message.assistant th {
    background: rgba(0,0,0,0.15);
    font-weight: 600;
  }
  .message.assistant a { color: var(--primary-color); }
  .message.assistant blockquote {
    border-left: 3px solid var(--divider-color);
    padding-left: 12px;
    color: var(--secondary-text-color);
    margin: 8px 0;
  }

  /* ===== Tool calls ===== */
  .tool-call-row {
    display: flex;
    align-self: flex-start;
    max-width: 100%;
  }
  .tool-call {
    max-width: min(360px, 100%);
    background: var(--secondary-background-color);
    border-left: 3px solid var(--accent-color, #ff9800);
    border-radius: 6px;
    overflow: hidden;
  }
  .tool-call.error {
    border-left-color: var(--error-color, #f44336);
  }
  .tool-call > summary {
    list-style: none;
    cursor: pointer;
    padding: 6px 12px;
    font-size: 12px;
    line-height: 1.5;
    color: var(--secondary-text-color);
    font-family: var(--code-font-family, monospace);
    user-select: none;
    display: flex;
    align-items: center;
    gap: 5px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .tool-call > summary::-webkit-details-marker { display: none; }
  .tool-call > summary::before {
    content: "▶";
    font-size: 9px;
    transition: transform 0.15s;
    color: var(--secondary-text-color);
    flex-shrink: 0;
  }
  .tool-call[open] > summary::before { transform: rotate(90deg); }
  .tool-call .body {
    padding: 0 14px 10px 14px;
    font-size: 11px;
    color: var(--secondary-text-color);
    font-family: var(--code-font-family, monospace);
  }
  .tool-call .body pre {
    background: rgba(0,0,0,0.25);
    padding: 8px;
    border-radius: 4px;
    margin: 4px 0;
    overflow-x: auto;
    max-height: 240px;
    overflow-y: auto;
    color: var(--primary-text-color);
  }

  /* ===== Changes: tokens shared by the sidebar and the chips ===== */
  :host {
    position: relative;
    container-type: inline-size;
    --cc-open: var(--warning-color, #ff9800);
    --cc-ok: var(--success-color, #4caf50);
    --cc-err: var(--error-color, #db4437);
    /* Mixed toward the text colour: darker on light themes, lighter on dark
       ones, so amber/green text stays readable on its soft background. */
    --cc-open-ink: color-mix(in srgb, var(--cc-open) 62%, var(--primary-text-color));
    --cc-ok-ink: color-mix(in srgb, var(--cc-ok) 70%, var(--primary-text-color));
    --cc-err-ink: color-mix(in srgb, var(--cc-err) 75%, var(--primary-text-color));
    --cc-open-soft: color-mix(in srgb, var(--cc-open) 16%, transparent);
    --cc-ok-soft: color-mix(in srgb, var(--cc-ok) 16%, transparent);
    --cc-mute-soft: color-mix(in srgb, var(--secondary-text-color) 14%, transparent);
    --cc-code: color-mix(in srgb, var(--primary-text-color) 4%, var(--card-background-color));
    --cc-add: color-mix(in srgb, var(--cc-ok) 13%, transparent);
    --cc-del: color-mix(in srgb, var(--cc-err) 12%, transparent);
    --cc-addw: color-mix(in srgb, var(--cc-ok) 36%, transparent);
    --cc-delw: color-mix(in srgb, var(--cc-err) 32%, transparent);
    --cc-hover: rgba(127,127,127,0.12);
    --cc-mono: var(--code-font-family, ui-monospace, SFMono-Regular, Menlo, monospace);
  }
  .ch-ico {
    width: 32px; height: 32px; border-radius: 9px; flex-shrink: 0;
    display: grid; place-items: center;
  }
  .ch-ico svg { width: 18px; height: 18px; fill: currentColor; }
  .st-open { background: var(--cc-open-soft); color: var(--cc-open-ink); }
  .st-accepted { background: var(--cc-ok-soft); color: var(--cc-ok-ink); }
  .st-rejected, .st-reverted, .st-superseded { background: var(--cc-mute-soft); color: var(--secondary-text-color); }
  .stat { font: 12px var(--cc-mono); white-space: nowrap; }
  .stat .p { color: var(--cc-ok-ink); }
  .stat .m { color: var(--cc-err-ink); }
  .pill { font-size: 11px; font-weight: 500; border-radius: 10px; padding: 1px 8px; white-space: nowrap; }

  /* ===== Change chips in the chat ===== */
  .chip {
    align-self: flex-start; display: flex; align-items: center; gap: 10px;
    max-width: min(560px, 100%); padding: 8px 12px; cursor: pointer;
    border: 1px solid var(--divider-color); border-radius: 12px;
    background: var(--card-background-color); color: inherit; font: inherit; text-align: left;
    touch-action: manipulation;
  }
  .chip:hover { border-color: var(--primary-color); }
  .chip.sel { border-color: var(--primary-color); box-shadow: 0 0 0 3px color-mix(in srgb, var(--primary-color) 18%, transparent); }
  .chip-text { min-width: 0; flex: 1; }
  .chip-text b { display: block; font-size: 14px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .chip-text span { display: block; font-size: 12px; color: var(--secondary-text-color); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .chip.st-done-rejected .chip-text b { text-decoration: line-through; color: var(--secondary-text-color); }
  .chip.flash { animation: chip-flash 1.2s; }
  @keyframes chip-flash { 0%, 40% { box-shadow: 0 0 0 3px var(--primary-color); } 100% { box-shadow: none; } }
  @media (prefers-reduced-motion: reduce) { .chip.flash { animation: none; } }

  /* ===== Changes sidebar =====
     Desktop: a permanent third column next to the chat (like HA's own
     sidebars). Phone: a bottom sheet opened from the bar above the composer
     or from a chip. */
  .changes { display: flex; flex-direction: column; min-height: 0; min-width: 0; background: var(--card-background-color); }
  :host(:not([narrow])) .list-page { flex-basis: 300px; }
  :host(:not([narrow])) .changes { flex: 0 0 380px; border-left: 1px solid var(--divider-color); }
  :host(:not([narrow])) #changes-close, :host(:not([narrow])) .grab { display: none; }
  #list-toggle { display: none; }
  /* Not enough room for list + chat + sidebar: the chat list steps aside and
     a button in the chat header shows it as an overlay. */
  @container (max-width: 1120px) {
    :host(:not([narrow])) .list-page { display: none; }
    :host(:not([narrow])) #list-toggle { display: grid; }
    :host(:not([narrow])[data-list-open]) .list-page {
      display: flex; position: absolute; left: 0; top: 0; bottom: 0; width: 300px; z-index: 20;
      background: var(--primary-background-color); box-shadow: 4px 0 24px rgba(0,0,0,0.25);
    }
  }
  :host([narrow]) .changes { display: none; }
  :host([narrow][data-sheet][data-view="chat"]) .changes {
    display: flex; position: absolute; left: 0; right: 0; bottom: 0; height: 72%; z-index: 30;
    border-radius: 16px 16px 0 0; overflow: hidden; box-shadow: 0 -8px 30px rgba(0,0,0,0.3);
  }
  .sheet-scrim { display: none; }
  :host([narrow][data-sheet][data-view="chat"]) .sheet-scrim {
    display: block; position: absolute; inset: 0; z-index: 29; background: rgba(0,0,0,0.32);
  }
  .grab { width: 40px; height: 4px; border-radius: 2px; background: var(--divider-color); margin: 8px auto 0; flex-shrink: 0; }
  .changes .toolbar { background: var(--card-background-color); color: var(--primary-text-color); }
  .changes .toolbar-title { font-size: 17px; line-height: 1.3; }
  .ch-tabs { display: flex; align-items: center; gap: 6px; padding: 12px 12px 2px; flex-shrink: 0; }
  .ch-tabs .tab {
    border: 1px solid var(--divider-color); background: none; color: var(--primary-text-color);
    border-radius: 16px; padding: 4px 12px; font: 500 13px var(--paper-font-body1_-_font-family, "Roboto", sans-serif); cursor: pointer;
  }
  .ch-tabs .tab[aria-pressed="true"] { background: var(--primary-text-color); color: var(--card-background-color); border-color: var(--primary-text-color); }
  .ch-tabs .apply-all { margin-left: auto; }
  .ch-items { flex: 1; min-height: 0; overflow-y: auto; padding: 10px 12px calc(12px + env(safe-area-inset-bottom, 0px)); display: flex; flex-direction: column; gap: 8px; }
  .ch-item { border: 1px solid var(--divider-color); border-radius: 12px; background: var(--card-background-color); flex-shrink: 0; }
  .ch-item.sel { border-color: var(--primary-color); }
  .ch-head {
    display: flex; gap: 10px; align-items: flex-start; width: 100%; padding: 10px 12px;
    border: 0; background: none; color: inherit; font: inherit; text-align: left; cursor: pointer; border-radius: 12px;
  }
  .ch-head:hover { background: var(--cc-hover); }
  .ch-item.sel .ch-head { border-radius: 12px 12px 0 0; }
  .ch-text { flex: 1; min-width: 0; }
  .ch-text b { display: block; font-size: 14px; font-weight: 500; line-height: 1.35; overflow-wrap: anywhere; }
  .ch-text span { font-size: 12px; color: var(--secondary-text-color); }
  .ch-right { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; flex-shrink: 0; }
  .ch-det { border-top: 1px solid var(--divider-color); padding: 10px 12px 0; }
  .ch-summary { margin: 0 0 10px; font-size: 13px; color: var(--secondary-text-color); line-height: 1.45; }
  .what { margin: 0 0 10px; padding-left: 18px; font-size: 13px; line-height: 1.5; }
  .what li { margin: 3px 0; overflow-wrap: anywhere; }
  .what code { font: 12px var(--cc-mono); background: var(--cc-code); border: 1px solid var(--divider-color); border-radius: 4px; padding: 0 4px; }
  .what .arr { color: var(--secondary-text-color); }
  .mode { display: flex; gap: 4px; margin-bottom: 6px; }
  .mode button {
    border: 0; background: none; color: var(--secondary-text-color); cursor: pointer;
    font: 500 12px var(--paper-font-body1_-_font-family, "Roboto", sans-serif); padding: 3px 8px; border-radius: 6px;
  }
  .mode button[aria-pressed="true"] { background: var(--cc-hover); color: var(--primary-text-color); }
  .diff {
    background: var(--cc-code); color: var(--primary-text-color); border: 1px solid var(--divider-color);
    border-radius: 8px; font: 12px/1.6 var(--cc-mono); overflow-x: auto;
  }
  .diff-lines { min-width: max-content; }
  .ln { display: grid; grid-template-columns: 22px 1fr; white-space: pre; padding-right: 10px; }
  .ln i { font-style: normal; color: var(--secondary-text-color); text-align: center; user-select: none; }
  .ln.a { background: var(--cc-add); }
  .ln.d { background: var(--cc-del); }
  .ln.a i { color: var(--cc-ok-ink); }
  .ln.d i { color: var(--cc-err-ink); }
  .ln mark { border-radius: 3px; padding: 0 1px; color: inherit; }
  .ln.a mark { background: var(--cc-addw); }
  .ln.d mark { background: var(--cc-delw); }
  .fold, .gap {
    display: block; width: 100%; border: 0; text-align: left; padding: 3px 10px;
    font: 12px var(--paper-font-body1_-_font-family, "Roboto", sans-serif);
    background: var(--cc-hover);
  }
  .fold { color: var(--primary-color); cursor: pointer; }
  .fold:hover { text-decoration: underline; }
  .gap { color: var(--secondary-text-color); }
  .ch-foot {
    /* Sticks to the bottom of .ch-items (whose 12px bottom padding it
       covers) so Apply stays in reach below a long diff. */
    position: sticky; bottom: -12px; display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
    margin: 10px -12px 0; padding: 10px 12px; border-radius: 0 0 12px 12px;
    background: var(--card-background-color); border-top: 1px solid var(--divider-color);
  }
  .ch-foot .btn {
    font: 500 13px var(--paper-font-body1_-_font-family, "Roboto", sans-serif); border-radius: 18px; padding: 7px 16px;
    min-height: 36px; cursor: pointer; touch-action: manipulation;
    border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color);
  }
  .ch-foot .btn.ok { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); }
  .ch-foot .btn:disabled { opacity: 0.5; cursor: default; }
  .ch-foot .jump { margin-left: auto; }
  .ch-empty { color: var(--secondary-text-color); font-size: 13px; text-align: center; padding: 32px 12px; line-height: 1.5; }
  .changes-bar {
    display: flex; align-items: center; gap: 8px; margin: 0 14px 8px; padding: 9px 12px;
    border: 0; border-radius: 12px; cursor: pointer; text-align: left; touch-action: manipulation;
    background: var(--cc-open-soft); color: var(--cc-open-ink);
    font: 500 13px var(--paper-font-body1_-_font-family, "Roboto", sans-serif);
  }
  .changes-bar span { margin-left: auto; text-decoration: underline; }
  .changes-bar[hidden], :host(:not([narrow])) .changes-bar { display: none; }
  .service-payload {
    background: var(--cc-code); color: var(--primary-text-color); border: 1px solid var(--divider-color);
    padding: 10px; border-radius: 8px; font: 12px/1.5 var(--cc-mono); white-space: pre-wrap; overflow-wrap: anywhere;
  }
  button.link { background: none; border: 0; color: var(--primary-color); cursor: pointer; font: inherit; font-weight: 500; padding: 4px 6px; }

  .stream-notice { align-self: center; font-size: 12px; color: var(--secondary-text-color); font-style: italic; }
  .user-actions { display: flex; gap: 4px; justify-content: flex-end; margin-top: 2px; font-size: 12px; opacity: 0.75; }
  .user-actions:hover { opacity: 1; }
  .editing-bar {
    flex-basis: 100%; display: flex; align-items: center; gap: 8px; font-size: 13px;
    padding: 6px 10px; border-radius: 8px; background: var(--secondary-background-color);
  }
  .editing-bar button { margin-left: auto; }

  /* ===== Composer ===== */
  .composer {
    border-top: 1px solid var(--divider-color);
    padding: 16px 24px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    position: relative;
  }
  .composer-row {
    display: flex;
    gap: 8px;
    align-items: stretch;
  }
  .attach-btn {
    background: var(--secondary-background-color);
    color: var(--primary-text-color);
    border: 1px solid var(--divider-color);
    border-radius: 8px;
    cursor: pointer;
    padding: 0 10px;
    font-size: 18px;
    line-height: 1;
  }
  .attach-btn:hover { background: var(--primary-background-color); }
  .attachments {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }
  .attachment {
    position: relative;
    width: 64px;
    height: 64px;
    border-radius: 6px;
    overflow: hidden;
    background: var(--secondary-background-color);
    border: 1px solid var(--divider-color);
  }
  .attachment img { width: 100%; height: 100%; object-fit: cover; }
  .attachment .remove {
    position: absolute;
    top: 2px;
    right: 2px;
    width: 20px;
    height: 20px;
    background: rgba(0,0,0,0.7);
    color: white;
    border: none;
    border-radius: 50%;
    cursor: pointer;
    font-size: 13px;
    line-height: 18px;
    padding: 0;
  }
  .composer.drag-active::after {
    content: "Drop image to attach";
    position: absolute;
    inset: 4px;
    border: 2px dashed var(--primary-color);
    border-radius: 10px;
    background: rgba(var(--rgb-primary-color, 33, 150, 243), 0.08);
    color: var(--primary-color);
    display: flex;
    align-items: center;
    justify-content: center;
    pointer-events: none;
    font-weight: 500;
  }
  .message-image {
    display: block;
    max-width: 100%;
    max-height: 320px;
    border-radius: 8px;
    margin: 4px 0;
  }
  .composer textarea {
    flex: 1;
    border: 1px solid var(--divider-color);
    border-radius: 8px;
    padding: 10px 12px;
    font-family: inherit;
    font-size: 14px;
    resize: none;
    background: var(--primary-background-color);
    color: var(--primary-text-color);
    min-height: 44px;
    max-height: 200px;
  }
  .composer button.send,
  .composer button.stop {
    background: var(--primary-color);
    color: white;
    border: none;
    border-radius: 8px;
    padding: 0 20px;
    cursor: pointer;
    min-width: 90px;
  }
  .composer button.stop { background: var(--error-color, #f44336); }
  .composer button:disabled { opacity: 0.5; cursor: not-allowed; }

  .typing-indicator {
    align-self: flex-start;
    font-size: 12px;
    color: var(--secondary-text-color);
    font-style: italic;
    padding: 4px 0;
  }

  .hint-banner {
    background: var(--warning-color, #ff9800);
    color: #000;
    padding: 8px 24px;
    font-size: 13px;
    line-height: 1.4;
    border-bottom: 1px solid var(--divider-color);
    white-space: pre-wrap;
  }
  .hint-banner code {
    background: rgba(0,0,0,0.15);
    padding: 1px 5px;
    border-radius: 3px;
    font-family: var(--code-font-family, monospace);
  }

  /* ===== Mobile / narrow viewport ===== */
  @media (max-width: 720px) {
    .toolbar-title { font-size: 18px; }
    .toolbar-title.two-line { font-size: 15px; }
    .messages { padding: 14px; gap: 12px; }
    .message { max-width: 92%; padding: 10px 14px; }
    .tool-call { max-width: 100%; }
    .composer { padding: 10px 14px; gap: 6px; }
    .composer textarea { font-size: 16px; /* prevent iOS zoom */ }
    .composer button.send,
    .composer button.stop { padding: 0 14px; min-width: 0; }
    .empty-state { padding: 0 12px; }
    .empty-state .examples { gap: 6px; }
    .empty-state .example { font-size: 13px; padding: 8px 10px; }
    .hint-banner { padding: 8px 14px; font-size: 12px; }
  }
`;

class ClaudeChatPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._sessions = [];
    this._activeSessionId = null;
    this._activeSession = null;
    this._models = [];
    this._selectedModel = null;
    this._isStreaming = false;
    this._streamingMessageEl = null;
    this._currentStreamingText = "";
    this._unsubStream = null;
    // Tool calls created during the current streaming turn — keyed by id.
    this._streamingToolCalls = {};
    this._diagnostics = null;
    // Pending image attachments (not yet sent), shape: [{data, media_type, previewUrl}]
    this._attachments = [];
    this._dragDepth = 0;
    // Session whose stream this element is subscribed to (send or re-attach).
    this._streamSessionId = null;
    this._editingLast = false;
    try { this._effort = localStorage.getItem(EFFORT_STORAGE_KEY) || ""; } catch (_) { this._effort = ""; }
    // Changes sidebar: expanded item (null = none), tab ("open" / "done",
    // null = pick on next render), Diff/Before/After mode, unfolded context
    // runs, and whether the next render should auto-expand the first item.
    this._resetChangesState();
    // Bumped per stream subscription; events from older ones are dropped.
    this._streamToken = 0;
    this._sending = false;
    this._onKeydown = (e) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (this._sheetOpen) this._setSheet(false);
      else if (this.hasAttribute("data-list-open")) this.removeAttribute("data-list-open");
    };
    // Phone: the bottom sheet has its own history entry (same URL, state
    // marker), so browser/hardware back closes it and stays in the chat.
    this._sheetOpen = false;
    this._sheetPushed = false;
    this._onPopstate = () => {
      if (history.state?.claudeChatSheet) return;
      this._sheetPushed = false;
      if (this._sheetOpen) this._setSheet(false);
    };
  }

  set hass(value) {
    const first = !this._hass;
    this._hass = value;
    if (first) {
      this._render();
      this._loadModels();
      this._loadDiagnostics();
      this._loadSessions();
      this._applyRoute();
      // If the websocket reconnects mid-stream, the stream events are gone
      // for good (we subscribe with resubscribe:false — see _sendMessage).
      // Reset the composer and re-render from the store's persisted state.
      this._hass.connection.addEventListener("ready", () => {
        if (this._isStreaming) {
          this._finishStreaming();
          if (this._activeSessionId) this._selectSession(this._activeSessionId);
        }
      });
    }
  }
  get hass() { return this._hass; }

  set narrow(value) {
    const narrow = !!value;
    if (narrow === this._narrow) return;
    this._narrow = narrow;
    this.toggleAttribute("narrow", narrow);
    if (!narrow && this._sheetOpen) this._setSheet(false);
    if (narrow) this.removeAttribute("data-list-open");
    this._maybeOpenLatest();
  }
  set route(value) {
    const changed = value?.path !== this._route?.path;
    this._route = value;
    if (changed) this._applyRoute();
  }
  get route() { return this._route; }
  set panel(_v) {}

  connectedCallback() {
    window.addEventListener("keydown", this._onKeydown);
    window.addEventListener("popstate", this._onPopstate);
    if (!this.shadowRoot.firstChild) {
      this._render();
    } else {
      // Re-attached after navigating away: the browser resets the scroll
      // container to the top, so jump back to the newest message.
      this._scrollToBottom();
    }
  }

  disconnectedCallback() {
    window.removeEventListener("keydown", this._onKeydown);
    window.removeEventListener("popstate", this._onPopstate);
  }

  // --- API helpers ---------------------------------------------------------

  async _send(type, payload = {}) {
    return this._hass.connection.sendMessagePromise({ type, ...payload });
  }

  async _loadModels() {
    try {
      const res = await this._send("claude_chat/list_models");
      this._models = res.models || [];
      const saved = localStorage.getItem(MODEL_STORAGE_KEY);
      // The list is now fetched live from the Models API — a previously
      // saved id may no longer exist. Fall back to the configured default.
      const valid = (id) => id && this._models.some((m) => m.id === id);
      this._selectedModel =
        (valid(saved) && saved) ||
        (valid(res.default) && res.default) ||
        res.default || this._models[0]?.id;
      this._renderHeader();
    } catch (err) {
      console.warn("Could not load models", err);
    }
  }

  async _loadDiagnostics() {
    try {
      this._diagnostics = await this._send("claude_chat/diagnostics");
      // MCP-only setup (no API key): approve changes here, chat in claude.ai.
      this.toggleAttribute("data-no-chat", this._diagnostics.chat_enabled === false);
      this._renderHintBanner();
      this._renderList();
    } catch (err) {
      console.warn("Could not load diagnostics", err);
    }
  }

  async _loadSessions() {
    try {
      const res = await this._send("claude_chat/list_sessions");
      this._sessions = res.sessions || [];
      this._sessionsLoaded = true;
      this._renderList();
      this._maybeOpenLatest();
    } catch (err) {
      this._showError("Could not load sessions: " + err.message);
    }
  }

  // On the list URL: open the most recent chat. Desktop always (a chat is
  // always shown next to the list); phone only when entering the panel — after
  // tapping back, the list stays.
  _maybeOpenLatest() {
    if (!this._hass || !this._sessionsLoaded || this._routeSessionId()) return;
    const entering = !this._entered;
    this._entered = true;
    if (this._narrow && !entering) return;
    const latest = this._sessions[0];
    if (latest) {
      this._navigate(`/${latest.id}`, true);
    } else if (!this._narrow && this._activeSession) {
      this._activeSessionId = null;
      this._activeSession = null;
      this._renderHeader();
      this._renderChat();
    }
  }

  // Called on the first message of /new: create the session, then swap the
  // URL in place (no extra history entry — back still goes to the list).
  async _createSession() {
    const res = await this._send("claude_chat/create_session", { title: "New chat" });
    this._activeSessionId = res.id;
    this._activeSession = { ...res, messages: res.messages || [], pending_changes: res.pending_changes || [] };
    this._navigate(`/${res.id}`, true);
    this._loadSessions();
  }

  async _deleteSession(id, title) {
    if (!confirm(title ? `Delete “${title}”?` : "Delete this chat?")) return;
    await this._send("claude_chat/delete_session", { session_id: id });
    const wasOpen = this._activeSessionId === id;
    if (wasOpen) {
      if (this._isStreaming) this._finishStreaming();
      this._activeSessionId = null;
      this._activeSession = null;
    }
    await this._loadSessions();
    if (wasOpen && this._view === "chat") this._goBack();
  }

  async _selectSession(id) {
    // Leaving a chat that is still streaming: stop listening (the run goes
    // on server-side; we re-attach when the chat is opened again).
    if (this._isStreaming && this._streamSessionId !== id) this._finishStreaming();
    this._editingLast = false;
    if (id !== this._activeSessionId) {
      this._resetChangesState();
      if (this._sheetOpen) this._setSheet(false);
    }
    this._activeSessionId = id;
    const res = await this._send("claude_chat/get_session", { session_id: id });
    this._activeSession = res;
    this._view = "chat";
    this._applyView();
    this._renderList();  // highlight the open chat (desktop)
    this._renderHeader();
    this._renderChat();
    this._renderAttachments();
    this._restoreDraft();
    if (res.streaming && !this._isStreaming) this._resumeStream(id);
  }

  // Re-attach to a reply that is still being generated (after a reload,
  // reconnect, or coming back to the chat): the server replays what was
  // streamed so far, then continues live.
  async _resumeStream(sessionId) {
    this._isStreaming = true;
    this._streamSessionId = sessionId;
    this._currentStreamingText = "";
    this._streamingToolCalls = {};
    this._streamingMessageEl = null;
    this._setComposerStreaming(true);
    this._appendTypingIndicator();
    let gotEvent = false;
    try {
      await this._subscribeStream(
        { type: "claude_chat/subscribe_stream", session_id: sessionId },
        () => { gotEvent = true; },
      );
    } catch (err) {
      this._finishStreaming();
      return;
    }
    // The run may have finished between get_session and subscribing — then
    // no event ever comes; fall back to the stored state.
    setTimeout(async () => {
      if (gotEvent || !this._isStreaming || this._streamSessionId !== sessionId) return;
      const res = await this._send("claude_chat/get_session", { session_id: sessionId });
      if (!res.streaming && this._streamSessionId === sessionId) {
        this._finishStreaming();
        if (this._activeSessionId === sessionId) {
          this._activeSession = res;
          this._renderChat();
          this._renderHeader();
        }
      }
    }, 1500);
  }

  async _approveChange(changeId) {
    try {
      await this._send("claude_chat/approve_change", {
        session_id: this._activeSessionId,
        change_id: changeId,
      });
      await this._selectSession(this._activeSessionId);
    } catch (err) {
      alert("Failed to apply change: " + err.message);
    }
  }

  async _revertChange(changeId) {
    if (!confirm(
      "Undo this change? This restores the state from right before it was " +
      "applied — later manual edits to the same item are overwritten."
    )) return;
    try {
      await this._send("claude_chat/revert_change", {
        session_id: this._activeSessionId,
        change_id: changeId,
      });
      await this._selectSession(this._activeSessionId);
    } catch (err) {
      alert("Failed to undo change: " + err.message);
    }
  }

  async _rejectChange(changeId) {
    await this._send("claude_chat/reject_change", {
      session_id: this._activeSessionId,
      change_id: changeId,
    });
    await this._selectSession(this._activeSessionId);
  }

  // --- streaming chat ------------------------------------------------------

  async _sendMessage(textOverride, { retry = false } = {}) {
    const textarea = this.shadowRoot.querySelector("textarea");
    const text = retry ? "" : (textOverride ?? textarea.value).trim();
    const hasAttachments = this._attachments.length > 0;
    const replaceLast = retry || this._editingLast;
    // The guard must hold across the create_session await below: a second
    // Enter during it (phone double-Enter) otherwise sent the message twice,
    // and the second send cancelled the first stream server-side.
    if ((!text && !hasAttachments && !retry) || this._isStreaming || this._sending) return;
    this._sending = true;
    try {
      if (!this._activeSessionId) await this._createSession();
    } catch (err) {
      this._showError("Could not start the chat: " + err.message);
      return;
    } finally {
      this._sending = false;
    }

    // Retry / edit: drop the last user message and everything after it
    // locally too, so the optimistic render matches what the server does.
    let originalContent = [];
    if (replaceLast) {
      const msgs = this._activeSession.messages;
      const idx = lastUserMessageIndex(msgs);
      if (idx < 0) return;
      originalContent = msgs[idx].content || [];
      msgs.splice(idx);
      this._editingLast = false;
    }

    if (!textOverride) textarea.value = "";
    this._clearDraft();
    this._isStreaming = true;
    this._currentStreamingText = "";
    this._streamingToolCalls = {};

    // Snapshot images for the WS payload, then clear preview state.
    const images = this._attachments.map((a) => ({
      data: a.data,
      media_type: a.media_type,
    }));
    // Optimistic local content for immediate render (preview URLs still alive).
    const optimisticContent = [
      ...this._attachments.map((a) => ({
        type: "image_ref",
        _previewUrl: a.previewUrl,
        media_type: a.media_type,
      })),
    ];
    if (retry) optimisticContent.push(...originalContent);
    else if (replaceLast) optimisticContent.unshift(...originalContent.filter((b) => b.type === "image_ref"));
    if (text) optimisticContent.push({ type: "text", text });
    this._streamSessionId = this._activeSessionId;
    this._activeSession.messages.push({
      role: "user",
      content: optimisticContent,
      created_at: Date.now() / 1000,
    });
    // Don't revoke preview URLs yet — the optimistic message uses them
    // until the server responds with `done` and we re-render with the
    // server-side filenames.
    this._attachments = [];
    this._renderAttachments();
    this._renderChat();
    this._setComposerStreaming(true);
    this._appendTypingIndicator();

    try {
      await this._subscribeStream(
        {
          type: "claude_chat/send_message",
          session_id: this._activeSessionId,
          text,
          model: this._selectedModel,
          images,
          ...(this._activeEffort() ? { effort: this._activeEffort() } : {}),
          ...(replaceLast ? { replace_last: true } : {}),
        },
      );
    } catch (err) {
      this._showError("Send failed: " + err.message);
      this._finishStreaming();
    }
  }

  _stop() {
    if (!this._isStreaming) return;
    if (this._unsubStream) {
      this._unsubscribeQuietly();
      this._unsubStream = null;
    }
    this._finishStreaming();
    // Tell the backend to cancel the inflight stream and return clean state.
    // Using send_message (fire-and-forget) because we only need the result to re-render.
    if (this._activeSessionId && this._hass) {
      this._hass.connection.sendMessagePromise({
        type: "claude_chat/abort",
        session_id: this._activeSessionId,
      }).then(result => {
        if (result.session) {
          if (result.session.id === this._activeSessionId) {
            this._activeSession = result.session;
            this._renderChat();
            this._renderHeader();
          }
          this._loadSessions();
        }
      }).catch(() => {
        // Fallback: just re-fetch if abort command fails (older backend).
        this._selectSession(this._activeSessionId);
      });
    }
  }

  _onStreamEvent(event) {
    switch (event.type) {
      case "text_delta":
        this._appendStreamingText(event.text);
        break;
      case "tool_use_start":
        this._removeTypingIndicator();
        this._appendToolCall(event.name, event.id);
        break;
      case "tool_result":
        this._completeToolCall(event.id, event.result);
        this._appendTypingIndicator();
        break;
      case "turn_complete":
        break;
      case "fallback": {
        // The selected model's safety filter declined; the API re-ran the
        // request on another model (server-side fallback).
        const name = this._models.find((m) => m.id === event.model)?.name || event.model;
        const note = document.createElement("div");
        note.className = "stream-notice";
        note.textContent = `The selected model declined this request — ${name} answered instead.`;
        this.shadowRoot.querySelector("#messages")?.appendChild(note);
        break;
      }
      case "done":
        this._finishStreaming();
        // The user may have opened another chat while this one streamed.
        if (event.session.id === this._activeSessionId) {
          const known = new Set((this._activeSession?.pending_changes || []).map((c) => c.id));
          this._activeSession = event.session;
          // Freshly proposed changes: show the Open tab with the first new one.
          const fresh = this._openPendingChanges().find((c) => !known.has(c.id));
          if (fresh) {
            this._sideTab = "open";
            this._selChangeId = fresh.id;
            this._diffMode = "diff";
          }
          this._renderChat();
          this._renderHeader();
        }
        this._loadSessions();
        break;
      case "error":
        this._showError(event.error);
        this._finishStreaming();
        break;
    }
  }

  // Exactly one stream subscription at a time: an older one is dropped, and
  // events from a subscription that is no longer current are ignored.
  async _subscribeStream(message, onEvent) {
    if (this._unsubStream) {
      this._unsubscribeQuietly();
      this._unsubStream = null;
    }
    const token = ++this._streamToken;
    const unsub = await this._hass.connection.subscribeMessage(
      (event) => {
        if (token !== this._streamToken) return;
        onEvent?.(event);
        this._onStreamEvent(event);
      },
      message,
      // CRITICAL: without this, home-assistant-js-websocket re-sends the
      // whole command on every reconnect (default resubscribe:true) — and
      // a stream interrupted by a disconnect never gets its `done`, so its
      // subscription stays registered and replays the message on EVERY
      // future reconnect. That duplicated user messages and re-ran Claude.
      { resubscribe: false }
    );
    if (token === this._streamToken) {
      this._unsubStream = unsub;
    } else {
      // Finished or replaced while subscribing.
      Promise.resolve().then(unsub).catch(() => {});
    }
  }

  _finishStreaming() {
    this._streamToken++;
    this._isStreaming = false;
    this._streamSessionId = null;
    this._streamingMessageEl = null;
    this._streamingToolCalls = {};
    this._removeTypingIndicator();
    this._setComposerStreaming(false);
    if (this._unsubStream) {
      this._unsubscribeQuietly();
      this._unsubStream = null;
    }
  }

  _unsubscribeQuietly() {
    // The backend ends the subscription itself once the stream is done, so
    // unsubscribing afterwards rejects with "Subscription not found" — async,
    // which a plain try/catch doesn't catch.
    try {
      Promise.resolve(this._unsubStream()).catch(() => {});
    } catch (_) {}
  }

  _setComposerStreaming(streaming) {
    const composer = this.shadowRoot.querySelector(".composer");
    if (!composer) return;
    composer.querySelector(".send").style.display = streaming ? "none" : "";
    composer.querySelector(".stop").style.display = streaming ? "" : "none";
    const ta = composer.querySelector("textarea");
    ta.disabled = streaming;
    if (!streaming) ta.focus();
  }

  _appendStreamingText(text) {
    this._removeTypingIndicator();
    if (!this._streamingMessageEl) {
      const messages = this.shadowRoot.querySelector(".messages");
      const row = document.createElement("div");
      row.className = "message-row assistant";
      this._streamingMessageEl = document.createElement("div");
      this._streamingMessageEl.className = "message assistant";
      row.appendChild(this._streamingMessageEl);
      messages.appendChild(row);
    }
    this._currentStreamingText += text;
    // Render markdown live as it streams.
    this._streamingMessageEl.innerHTML = renderMarkdown(this._currentStreamingText);
    this._scrollToBottom();
  }

  _appendToolCall(name, id) {
    const messages = this.shadowRoot.querySelector(".messages");
    const row = document.createElement("div");
    row.className = "tool-call-row";
    const el = document.createElement("details");
    el.className = "tool-call";
    el.innerHTML = `
      <summary>🔧 ${escapeHtml(name)} <span class="status">…</span></summary>
      <div class="body"><em>running…</em></div>
    `;
    row.appendChild(el);
    messages.appendChild(row);
    this._streamingToolCalls[id] = el;
    // Reset streaming bubble — text after a tool call goes into a new bubble.
    this._streamingMessageEl = null;
    this._currentStreamingText = "";
    this._scrollToBottom();
  }

  _completeToolCall(id, result) {
    const el = this._streamingToolCalls[id];
    if (!el) return;
    const ok = !result?.error;
    if (!ok) el.classList.add("error");
    const status = el.querySelector(".status");
    if (status) {
      status.textContent = ok ? "✓" : "✗";
      status.style.color = ok ? "var(--success-color, #4caf50)" : "var(--error-color, #f44336)";
    }
    const body = el.querySelector(".body");
    if (body) {
      body.innerHTML = `<pre>${escapeHtml(JSON.stringify(result, null, 2)).slice(0, 8000)}</pre>`;
    }
  }

  _appendTypingIndicator() {
    if (this.shadowRoot.querySelector(".typing-indicator")) return;
    const messages = this.shadowRoot.querySelector(".messages");
    const el = document.createElement("div");
    el.className = "typing-indicator";
    el.textContent = "Claude is thinking…";
    messages.appendChild(el);
    this._scrollToBottom();
  }

  _removeTypingIndicator() {
    const el = this.shadowRoot.querySelector(".typing-indicator");
    if (el) el.remove();
  }

  _scrollToBottom() {
    this._stickToBottom = true;
    const messages = this.shadowRoot.querySelector(".messages");
    if (!messages) return;
    messages.scrollTop = messages.scrollHeight;
    // Once more after layout settles — right after (re)attach or a big
    // re-render, scrollHeight isn't final yet in the same frame. If the
    // panel is still hidden (height 0) even that is a no-op, but then the
    // ResizeObserver set up in _render fires once it becomes visible and
    // finishes the job.
    requestAnimationFrame(() => {
      messages.scrollTop = messages.scrollHeight;
    });
  }

  _showError(text) {
    const messages = this.shadowRoot.querySelector(".messages");
    if (!messages) return;
    const el = document.createElement("div");
    el.className = "message assistant";
    el.style.borderLeft = "3px solid var(--error-color, #f44336)";
    el.textContent = "⚠ " + text;
    messages.appendChild(el);
    this._scrollToBottom();
  }

  // --- rendering -----------------------------------------------------------

  _render() {
    this.shadowRoot.innerHTML = `
      <style>${STYLES}</style>
      <section class="page list-page">
        <div class="toolbar" id="list-toolbar"></div>
        <div class="list-scroll" id="session-list"></div>
        <button class="fab" id="new-chat">
          <svg viewBox="0 0 24 24"><path d="M19,13H13V19H11V13H5V11H11V5H13V11H19V13Z"/></svg>New chat
        </button>
      </section>
      <section class="page main">
        <div class="toolbar">
          <button class="icon-btn" id="back" aria-label="Back" title="Back">
            <svg viewBox="0 0 24 24"><path d="M20,11V13H8L13.5,18.5L12.08,19.92L4.16,12L12.08,4.08L13.5,5.5L8,11H20Z"/></svg>
          </button>
          <button class="icon-btn" id="list-toggle" aria-label="Chats" title="Chats">
            <svg viewBox="0 0 24 24"><path d="M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16"/></svg>
          </button>
          <div class="toolbar-title two-line" id="chat-title">New chat</div>
          <button class="icon-btn" id="chat-menu-btn" aria-label="More" aria-haspopup="menu">
            <svg viewBox="0 0 24 24"><path d="M12,16A2,2 0 0,1 14,18A2,2 0 0,1 12,20A2,2 0 0,1 10,18A2,2 0 0,1 12,16M12,10A2,2 0 0,1 14,12A2,2 0 0,1 12,14A2,2 0 0,1 10,12A2,2 0 0,1 12,10M12,4A2,2 0 0,1 14,6A2,2 0 0,1 12,8A2,2 0 0,1 10,6A2,2 0 0,1 12,4Z"/></svg>
          </button>
          <div class="overflow-menu" id="chat-menu" role="menu" hidden></div>
        </div>
        <div id="hint-banner-slot"></div>
        <div class="messages" id="messages"></div>
        <button class="changes-bar" id="changes-bar" hidden></button>
        <div class="composer">
          <div class="attachments" id="attachments"></div>
          <div class="composer-row">
            <button class="attach-btn" id="attach" title="Attach image">📎</button>
            <textarea
              placeholder="Ask Claude to inspect or modify your Home Assistant…"
              rows="2"
            ></textarea>
            <button class="send">Send</button>
            <button class="stop" style="display:none">Stop</button>
          </div>
          <input type="file" id="file-picker" accept="image/png,image/jpeg,image/gif,image/webp" multiple style="display:none">
        </div>
      </section>
      <div class="sheet-scrim" id="sheet-scrim"></div>
      <section class="changes" id="changes" aria-label="Changes in this chat">
        <div class="grab"></div>
        <div class="toolbar">
          <div class="toolbar-title">Changes<small>in this chat</small></div>
          <button class="icon-btn" id="changes-close" aria-label="Close" title="Close">
            <svg viewBox="0 0 24 24"><path d="M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41Z"/></svg>
          </button>
        </div>
        <div class="ch-tabs" id="changes-tabs"></div>
        <div class="ch-items" id="changes-items"></div>
      </section>
    `;
    this.shadowRoot.querySelector("#new-chat").addEventListener("click", () =>
      this._navigate("/new")
    );
    this.shadowRoot.querySelector("#back").addEventListener("click", () => this._goBack());
    this.shadowRoot.querySelector("#list-toggle").addEventListener("click", (e) => {
      e.stopPropagation();
      this.toggleAttribute("data-list-open");
    });
    this.shadowRoot.querySelector("#changes-close").addEventListener("click", () => this._setSheet(false));
    this.shadowRoot.querySelector("#sheet-scrim").addEventListener("click", () => this._setSheet(false));
    this.shadowRoot.querySelector("#changes-bar").addEventListener("click", () => this._setSheet(true));
    this.shadowRoot.querySelector("#changes").addEventListener("click", (e) => this._onChangesClick(e));
    this.shadowRoot.querySelector("#messages").addEventListener("click", (e) => {
      const chip = e.target.closest(".chip[data-change-id]");
      if (chip) this._pickChange(chip.dataset.changeId, { fromChip: true });
    });
    const menuBtn = this.shadowRoot.querySelector("#chat-menu-btn");
    menuBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      this._toggleChatMenu();
    });
    this.shadowRoot.addEventListener("click", (e) => {
      for (const menu of this.shadowRoot.querySelectorAll(".overflow-menu")) {
        if (!menu.hidden && !menu.contains(e.target)) menu.hidden = true;
      }
      // Overlay chat list (medium widths): any click outside it closes it.
      if (this.hasAttribute("data-list-open") && !e.target.closest(".list-page")) {
        this.removeAttribute("data-list-open");
      }
    });
    this.shadowRoot.querySelector(".composer .send").addEventListener("click", () =>
      this._sendMessage()
    );
    this.shadowRoot.querySelector(".composer .stop").addEventListener("click", () =>
      this._stop()
    );
    const ta = this.shadowRoot.querySelector("textarea");
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        this._sendMessage();
      }
    });
    ta.addEventListener("input", () => this._saveDraft(ta.value));
    // Stick-to-bottom: scrolling programmatically or staying near the end
    // keeps the flag set; scrolling up to read clears it. The ResizeObserver
    // fires when the container gets its real size — crucially also when the
    // panel is (re)shown after navigating away, when scroll attempts made
    // while it was hidden (height 0) were no-ops.
    const messages = this.shadowRoot.querySelector("#messages");
    this._stickToBottom = true;
    messages.addEventListener("scroll", () => {
      this._stickToBottom =
        messages.scrollHeight - messages.scrollTop - messages.clientHeight < 100;
    });
    if (this._resizeObserver) this._resizeObserver.disconnect();
    this._resizeObserver = new ResizeObserver(() => {
      if (this._stickToBottom) messages.scrollTop = messages.scrollHeight;
    });
    this._resizeObserver.observe(messages);
    this._renderListToolbar();
    this._applyView();
    this._renderChanges();

    // Image attachments: paperclip, file picker, drag/drop, paste.
    const composer = this.shadowRoot.querySelector(".composer");
    const picker = this.shadowRoot.querySelector("#file-picker");
    this.shadowRoot.querySelector("#attach").addEventListener("click", () =>
      picker.click()
    );
    picker.addEventListener("change", async (e) => {
      for (const f of e.target.files) await this._addFile(f);
      picker.value = "";
    });
    ta.addEventListener("paste", async (e) => {
      const items = e.clipboardData?.items || [];
      for (const item of items) {
        if (item.type.startsWith("image/")) {
          const file = item.getAsFile();
          if (file) await this._addFile(file);
        }
      }
    });
    composer.addEventListener("dragenter", (e) => {
      if (!e.dataTransfer?.types?.includes("Files")) return;
      e.preventDefault();
      this._dragDepth++;
      composer.classList.add("drag-active");
    });
    composer.addEventListener("dragover", (e) => e.preventDefault());
    composer.addEventListener("dragleave", () => {
      this._dragDepth = Math.max(0, this._dragDepth - 1);
      if (this._dragDepth === 0) composer.classList.remove("drag-active");
    });
    composer.addEventListener("drop", async (e) => {
      e.preventDefault();
      this._dragDepth = 0;
      composer.classList.remove("drag-active");
      for (const f of e.dataTransfer?.files || []) await this._addFile(f);
    });
  }

  async _addFile(file) {
    if (!file || !file.type.startsWith("image/")) return;
    const allowed = ["image/png", "image/jpeg", "image/gif", "image/webp"];
    if (!allowed.includes(file.type)) {
      alert(`Unsupported image type: ${file.type}`);
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      alert("Image larger than 10 MB — not attached.");
      return;
    }
    const data = await this._fileToBase64(file);
    const previewUrl = URL.createObjectURL(file);
    this._attachments.push({ data, media_type: file.type, previewUrl });
    this._renderAttachments();
  }

  _fileToBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = reader.result || "";
        // strip the "data:image/png;base64," prefix
        const comma = result.indexOf(",");
        resolve(comma >= 0 ? result.slice(comma + 1) : result);
      };
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
  }

  _renderAttachments() {
    const wrap = this.shadowRoot.querySelector("#attachments");
    if (!wrap) return;
    wrap.innerHTML = "";
    if (this._editingLast) {
      const bar = document.createElement("div");
      bar.className = "editing-bar";
      bar.innerHTML = `✎ Editing your last message — sending replaces it and Claude answers again.
        <button class="link">Cancel</button>`;
      bar.querySelector("button").addEventListener("click", () => {
        this._editingLast = false;
        const ta = this.shadowRoot.querySelector("textarea");
        ta.value = "";
        this._renderAttachments();
      });
      wrap.appendChild(bar);
    }
    this._attachments.forEach((att, idx) => {
      const el = document.createElement("div");
      el.className = "attachment";
      el.innerHTML = `<img src="${att.previewUrl}"><button class="remove" title="Remove">×</button>`;
      el.querySelector(".remove").addEventListener("click", () => {
        URL.revokeObjectURL(att.previewUrl);
        this._attachments.splice(idx, 1);
        this._renderAttachments();
      });
      wrap.appendChild(el);
    });
  }

  _clearAttachments() {
    for (const a of this._attachments) URL.revokeObjectURL(a.previewUrl);
    this._attachments = [];
    this._renderAttachments();
  }

  // --- navigation: list page ⇄ chat page, one URL each ----------------------
  // /claude-chat → list, /claude-chat/<id> → chat, /claude-chat/new → empty
  // chat whose session is created on the first message. HA feeds the URL
  // back through the `route` setter, so browser back/forward just work.

  get _prefix() {
    return this._route?.prefix || "/claude-chat";
  }

  _navigate(path, replace = false) {
    const url = this._prefix + path;
    if (replace) history.replaceState(history.state, "", url);
    else {
      history.pushState({ claudeChatFromList: !this._routeSessionId() }, "", url);
    }
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace } }));
  }

  _goBack() {
    // Came from our own list → real history back (keeps the stack clean);
    // deep link / reload → replace with the list.
    if (history.state?.claudeChatFromList) history.back();
    else this._navigate("", true);
  }

  _routeSessionId() {
    const path = (this._route?.path || "").replace(/^\/+|\/+$/g, "");
    return path || null;
  }

  async _applyRoute() {
    if (!this._hass || !this.shadowRoot.firstChild) return;
    const id = this._routeSessionId();
    if (id !== this._activeSessionId && this._sheetOpen) this._setSheet(false);
    if (!id) {
      this._view = "list";
      this._applyView();
      this._renderList();
      this._maybeOpenLatest();
      return;
    }
    this._view = "chat";
    this._entered = true;  // already in a chat: back must land on the list
    this._applyView();
    if (id === "new") {
      if (this._isStreaming) this._finishStreaming();
      this._editingLast = false;
      if (this._activeSessionId !== null || this._activeSession) {
        this._activeSessionId = null;
        this._activeSession = null;
        this._resetChangesState();
        this._renderHeader();
        this._renderChat();
        this._restoreDraft();
        this._renderList();
      }
      this.shadowRoot.querySelector("textarea")?.focus();
      return;
    }
    // Same chat (e.g. coming back while it streams): keep live DOM.
    if (id === this._activeSessionId && this._activeSession) return;
    try {
      await this._selectSession(id);
    } catch (err) {
      this._navigate("", true);
    }
  }

  _applyView() {
    this.setAttribute("data-view", this._view || "list");
  }

  _renderListToolbar() {
    const bar = this.shadowRoot.querySelector("#list-toolbar");
    if (!bar) return;
    if (this._searching) {
      bar.innerHTML = `
        <button class="icon-btn" id="search-close" aria-label="Close search">
          <svg viewBox="0 0 24 24"><path d="M20,11V13H8L13.5,18.5L12.08,19.92L4.16,12L12.08,4.08L13.5,5.5L8,11H20Z"/></svg>
        </button>
        <input class="toolbar-search" id="search" placeholder="Search chats" aria-label="Search chats">`;
      const input = bar.querySelector("#search");
      input.value = this._searchQuery || "";
      input.addEventListener("input", () => {
        this._searchQuery = input.value;
        this._renderList();
      });
      bar.querySelector("#search-close").addEventListener("click", () => {
        this._searching = false;
        this._searchQuery = "";
        this._renderListToolbar();
        this._renderList();
      });
      input.focus();
      return;
    }
    bar.innerHTML = `
      <button class="icon-btn" id="ha-menu" aria-label="Toggle sidebar" title="Toggle sidebar">
        <svg viewBox="0 0 24 24"><path d="M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16"/></svg>
      </button>
      <div class="toolbar-title">Claude Chat</div>
      <button class="icon-btn" id="list-menu-btn" aria-label="More" aria-haspopup="menu">
        <svg viewBox="0 0 24 24"><path d="M12,16A2,2 0 0,1 14,18A2,2 0 0,1 12,20A2,2 0 0,1 10,18A2,2 0 0,1 12,16M12,10A2,2 0 0,1 14,12A2,2 0 0,1 12,14A2,2 0 0,1 10,12A2,2 0 0,1 12,10M12,4A2,2 0 0,1 14,6A2,2 0 0,1 12,8A2,2 0 0,1 10,6A2,2 0 0,1 12,4Z"/></svg>
      </button>
      <div class="overflow-menu" id="list-menu" role="menu" hidden></div>
      <button class="icon-btn" id="search-open" aria-label="Search chats" title="Search">
        <svg viewBox="0 0 24 24"><path d="M9.5,3A6.5,6.5 0 0,1 16,9.5C16,11.11 15.41,12.59 14.44,13.73L14.71,14H15.5L20.5,19L19,20.5L14,15.5V14.71L13.73,14.44C12.59,15.41 11.11,16 9.5,16A6.5,6.5 0 0,1 3,9.5A6.5,6.5 0 0,1 9.5,3M9.5,5C7,5 5,7 5,9.5C5,12 7,14 9.5,14C12,14 14,12 14,9.5C14,7 12,5 9.5,5Z"/></svg>
      </button>`;
    // Same event ha-menu-button fires: toggles HA's own navigation drawer.
    bar.querySelector("#ha-menu").addEventListener("click", () =>
      this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }))
    );
    bar.querySelector("#search-open").addEventListener("click", () => {
      this._searching = true;
      this._renderListToolbar();
    });
    // Order in the toolbar: search left of ⋮ (like HA's settings page).
    bar.appendChild(bar.querySelector("#list-menu-btn"));
    bar.appendChild(bar.querySelector("#list-menu"));
    bar.querySelector("#list-menu-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      const menu = bar.querySelector("#list-menu");
      if (!menu.hidden) { menu.hidden = true; return; }
      const empty = this._sessions.filter((s) => s.message_count === 0 && !s.has_pending);
      menu.innerHTML = `<button data-act="delete-empty" role="menuitem" ${empty.length ? "" : "disabled"}>
        Delete empty chats (${empty.length})</button>`;
      menu.querySelector('[data-act="delete-empty"]').addEventListener("click", async () => {
        menu.hidden = true;
        if (!empty.length || !confirm(`Delete ${empty.length} empty chat${empty.length === 1 ? "" : "s"}?`)) return;
        for (const s of empty) {
          await this._send("claude_chat/delete_session", { session_id: s.id });
        }
        await this._loadSessions();
      });
      menu.hidden = false;
    });
  }

  _toggleChatMenu() {
    const menu = this.shadowRoot.querySelector("#chat-menu");
    if (!menu.hidden) {
      menu.hidden = true;
      return;
    }
    const models = this._models.map((m) => `
      <button data-model="${escapeHtml(m.id)}" role="menuitemradio" aria-checked="${m.id === this._selectedModel}">
        <span class="check">${m.id === this._selectedModel ? "✓" : ""}</span>${escapeHtml(m.name)}
      </button>`).join("");
    const hasSession = !!this._activeSessionId;
    const efforts = this._models.find((m) => m.id === this._selectedModel)?.efforts || [];
    const active = this._activeEffort();
    const effortItems = efforts.length ? `
      <div class="menu-label">Effort</div>
      ${["", ...efforts].map((e) => `
        <button data-effort="${e}" role="menuitemradio" aria-checked="${e === active}">
          <span class="check">${e === active ? "✓" : ""}</span>${e ? escapeHtml(EFFORT_LABELS[e] || e) : "Model default"}
        </button>`).join("")}` : "";
    menu.innerHTML = `
      ${effortItems}
      ${effortItems ? '<div class="sep"></div>' : ""}
      <div class="menu-label">Model</div>
      ${models}
      ${hasSession ? `<div class="sep"></div>
        <button data-act="rename" role="menuitem">Rename</button>
        <button data-act="delete" class="danger" role="menuitem">Delete chat</button>` : ""}`;
    menu.querySelectorAll("[data-model]").forEach((b) =>
      b.addEventListener("click", () => {
        this._selectedModel = b.dataset.model;
        try { localStorage.setItem(MODEL_STORAGE_KEY, this._selectedModel); } catch (_) {}
        menu.hidden = true;
        this._renderHeader();
      })
    );
    menu.querySelectorAll("[data-effort]").forEach((b) =>
      b.addEventListener("click", () => {
        this._effort = b.dataset.effort;
        try { localStorage.setItem(EFFORT_STORAGE_KEY, this._effort); } catch (_) {}
        menu.hidden = true;
        this._renderHeader();
      })
    );
    menu.querySelector('[data-act="rename"]')?.addEventListener("click", () => {
      menu.hidden = true;
      this._renameSession();
    });
    menu.querySelector('[data-act="delete"]')?.addEventListener("click", () => {
      menu.hidden = true;
      this._deleteSession(this._activeSessionId);
    });
    menu.hidden = false;
  }

  async _renameSession() {
    const current = this._activeSession?.title || "";
    const title = prompt("Rename chat", current);
    if (!title || title.trim() === current) return;
    await this._send("claude_chat/rename_session", {
      session_id: this._activeSessionId,
      title: title.trim(),
    });
    this._activeSession.title = title.trim();
    this._renderHeader();
    this._loadSessions();
  }

  _draftKey(sessionId) {
    return `claude_chat:draft:${sessionId || "new"}`;
  }
  _saveDraft(text) {
    try {
      const key = this._draftKey(this._activeSessionId);
      if (text) localStorage.setItem(key, text);
      else localStorage.removeItem(key);
    } catch (_) {}
  }
  _restoreDraft() {
    try {
      const ta = this.shadowRoot.querySelector("textarea");
      if (!ta) return;
      const text = localStorage.getItem(this._draftKey(this._activeSessionId)) || "";
      ta.value = text;
    } catch (_) {}
  }
  _clearDraft() {
    try {
      localStorage.removeItem(this._draftKey(this._activeSessionId));
    } catch (_) {}
  }

  _renderHintBanner() {
    const slot = this.shadowRoot.querySelector("#hint-banner-slot");
    if (!slot) return;
    slot.innerHTML = "";
    if (this._diagnostics?.chat_enabled === false) {
      const banner = document.createElement("div");
      banner.className = "hint-banner";
      banner.textContent =
        "Chatting here needs an Anthropic API key (Settings → Devices & services → " +
        "Claude Chat → Configure). Changes Claude proposes from claude.ai via MCP " +
        "show up here for approval.";
      slot.appendChild(banner);
    }
    const hint = this._diagnostics?.automation_create_hint;
    if (!hint) return;
    const banner = document.createElement("div");
    banner.className = "hint-banner";
    // Bold-format any lines that look like config (indented or contain :)
    const formatted = escapeHtml(hint).replace(
      /(automation: !include automations\.yaml)/g,
      "<code>$1</code>"
    );
    banner.innerHTML = `⚠ ${formatted}`;
    slot.appendChild(banner);
  }

  _renderHeader() {
    const title = this.shadowRoot.querySelector("#chat-title");
    if (!title) return;
    const model = this._models.find((m) => m.id === this._selectedModel);
    const effort = this._activeEffort();
    const sub = [
      model?.name,
      effort ? `effort ${EFFORT_LABELS[effort] || effort}` : null,
      formatCost(this._activeSession?.cost_usd),
    ].filter(Boolean).join(" · ");
    title.innerHTML = `${escapeHtml(this._activeSession?.title || "New chat")}${
      sub ? `<small>${escapeHtml(sub)}</small>` : ""}`;
  }

  // The chosen effort, if the selected model supports it ("" = model default).
  _activeEffort() {
    const model = this._models.find((m) => m.id === this._selectedModel);
    return this._effort && (model?.efforts || []).includes(this._effort) ? this._effort : "";
  }

  _renderList() {
    const list = this.shadowRoot.querySelector("#session-list");
    if (!list) return;
    list.innerHTML = "";
    const q = (this._searchQuery || "").trim().toLowerCase();
    const sessions = this._sessions.filter((s) => !q || s.title.toLowerCase().includes(q));
    if (this._diagnostics?.chat_enabled === false) {
      list.insertAdjacentHTML("beforeend", `<div class="list-notice">
        MCP mode: chat with Claude in claude.ai or Claude Desktop. Changes it proposes
        appear here in “claude.ai · date” chats for approval. Add an API key in the
        integration options to also chat here.</div>`);
    }
    if (sessions.length === 0) {
      const empty = document.createElement("div");
      empty.className = "list-empty";
      empty.textContent = q ? "No chat matches." : "No chats yet — start one with New chat.";
      list.appendChild(empty);
      return;
    }
    let lastGroup = null;
    for (const s of sessions) {
      const group = groupForDate(s.updated_at);
      if (group !== lastGroup) {
        if (lastGroup) list.insertAdjacentHTML("beforeend", '<div class="list-divider"></div>');
        list.insertAdjacentHTML("beforeend", `<div class="list-group">${group}</div>`);
        lastGroup = group;
      }
      const row = document.createElement("button");
      row.className = "session-row" + (s.id === this._activeSessionId ? " active" : "");
      row.innerHTML = `
        <span class="session-avatar"><svg viewBox="0 0 24 24"><path d="M4,4H20A2,2 0 0,1 22,6V16A2,2 0 0,1 20,18H8L4,22V6A2,2 0 0,1 4,4Z"/></svg></span>
        <span class="session-text">
          <div class="session-title">${escapeHtml(s.title)}</div>
          <div class="session-meta">${escapeHtml([formatDate(s.updated_at), formatCost(s.cost_usd)].filter(Boolean).join(" · "))}</div>
        </span>
        ${s.has_pending ? `<span class="session-badge" title="${s.pending_count || ""} change(s) waiting for approval">● ${s.pending_count || ""}</span>` : ""}
        <span class="icon-btn session-delete" role="button" tabindex="0" aria-label="Delete chat" title="Delete chat">
          <svg viewBox="0 0 24 24"><path d="M19,4H15.5L14.5,3H9.5L8.5,4H5V6H19M6,19A2,2 0 0,0 8,21H16A2,2 0 0,0 18,19V7H6V19Z"/></svg>
        </span>
        <span class="session-chevron">›</span>`;
      row.addEventListener("click", (e) => {
        if (e.target.closest(".session-delete")) {
          e.stopPropagation();
          this._deleteSession(s.id, s.title);
          return;
        }
        this.removeAttribute("data-list-open");
        this._navigate(`/${s.id}`);
      });
      list.appendChild(row);
    }
  }

  _renderChat() {
    const messages = this.shadowRoot.querySelector("#messages");
    if (!messages) return;
    messages.innerHTML = "";
    this._renderChanges();

    if (!this._activeSession) {
      this._renderHeader();
      const examples = [
        "What temperature sensors do I have?",
        "Add a card to the test dashboard showing my living room temperature",
        "Show me all my automations",
      ];
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.innerHTML = `
        <h2>Hi 👋</h2>
        <p>Inspect your Home Assistant or build dashboard widgets in plain English. Every change is staged for your approval.</p>
        <div class="examples"></div>
      `;
      const examplesEl = empty.querySelector(".examples");
      examples.forEach((text) => {
        const ex = document.createElement("button");
        ex.className = "example";
        ex.textContent = text;
        ex.addEventListener("click", () => this._sendMessage(text));
        examplesEl.appendChild(ex);
      });
      messages.appendChild(empty);
      return;
    }

    this._renderHeader();

    // Build a quick lookup: pending_change_id → PendingChange.
    // Also track the latest pending change per target so older proposals
    // for the same resource (e.g. same automation re-edited) can render
    // as superseded.
    const pendingById = {};
    const latestByTarget = {};
    for (const c of this._activeSession.pending_changes || []) {
      c._rendered = false;
      pendingById[c.id] = c;
      latestByTarget[targetKeyFor(c)] = c.id;
    }
    for (const c of Object.values(pendingById)) {
      c._superseded = latestByTarget[targetKeyFor(c)] !== c.id;
    }

    for (const msg of this._activeSession.messages) {
      this._renderMessage(messages, msg, pendingById);
    }

    // Changes without a matching tool_use (e.g. proposed over MCP, whose
    // sessions have no messages) go at the end, so such chats aren't empty.
    for (const change of Object.values(pendingById)) {
      if (!change._rendered) this._renderChip(messages, change);
    }
    this._renderChanges();

    this._scrollToBottom();

    // Attached images load async and grow the content after we've already
    // scrolled — follow along as long as the user is still near the bottom.
    messages.querySelectorAll("img").forEach((img) => {
      if (img.complete) return;
      img.addEventListener("load", () => {
        const nearBottom =
          messages.scrollHeight - messages.scrollTop - messages.clientHeight < 200 + img.height;
        if (nearBottom) messages.scrollTop = messages.scrollHeight;
      }, { once: true });
    });
  }

  _renderMessage(container, msg, pendingById) {
    if (msg.role === "user") {
      const blocks = msg.content || [];
      const text = blocks
        .filter((b) => b.type === "text")
        .map((b) => b.text)
        .join("");
      const imageRefs = blocks.filter((b) => b.type === "image_ref");
      if (!text && imageRefs.length === 0) return;
      const row = document.createElement("div");
      row.className = "message-row user";
      const bubble = document.createElement("div");
      bubble.className = "message user";
      // Stop white-space:pre-wrap from squishing the image bubble layout.
      bubble.style.display = "flex";
      bubble.style.flexDirection = "column";
      bubble.style.gap = "6px";
      for (const ref of imageRefs) {
        const img = document.createElement("img");
        img.className = "message-image";
        img.src = ref._previewUrl
          || `/claude_chat_media/${this._activeSessionId}/${ref.filename}`;
        img.alt = "";
        bubble.appendChild(img);
      }
      if (text) {
        const p = document.createElement("div");
        p.style.whiteSpace = "pre-wrap";
        p.textContent = text;
        bubble.appendChild(p);
      }
      row.appendChild(bubble);
      const msgs = this._activeSession.messages;
      if (!this._isStreaming && msgs.indexOf(msg) === lastUserMessageIndex(msgs)) {
        const actions = document.createElement("div");
        actions.className = "user-actions";
        actions.innerHTML = `
          <button class="link retry" title="Send again — Claude answers anew">↻ Retry</button>
          <button class="link edit" title="Change this message and resend">✎ Edit</button>`;
        actions.querySelector(".retry").addEventListener("click", () => {
          if (confirm("Send this message again? Claude's last answer is replaced.")) {
            this._sendMessage(undefined, { retry: true });
          }
        });
        actions.querySelector(".edit").addEventListener("click", () => {
          const ta = this.shadowRoot.querySelector("textarea");
          ta.value = text;
          this._editingLast = true;
          this._renderAttachments();
          ta.focus();
        });
        row.appendChild(actions);
      }
      container.appendChild(row);
      return;
    }

    if (msg.role !== "assistant") return;

    // Build a quick lookup: tool_use_id → pending change produced by it.
    const pendingByToolUse = {};
    for (const c of Object.values(pendingById)) {
      if (c.source_tool_use_id) pendingByToolUse[c.source_tool_use_id] = c;
    }

    for (const block of msg.content || []) {
      if (block.type === "text") {
        if (!block.text) continue;
        const row = document.createElement("div");
        row.className = "message-row assistant";
        const bubble = document.createElement("div");
        bubble.className = "message assistant";
        bubble.innerHTML = renderMarkdown(block.text);
        row.appendChild(bubble);
        container.appendChild(row);
      } else if (block.type === "tool_use") {
        // Find the matching tool_result in the next user message to determine success.
        const toolOk = (() => {
          const msgIdx = this._activeSession.messages.indexOf(msg);
          const next = this._activeSession.messages[msgIdx + 1];
          if (!next || next.role !== "user") return true;
          const resultBlock = (next.content || []).find(b => b.type === "tool_result" && b.tool_use_id === block.id);
          if (!resultBlock) return true;
          try { return !JSON.parse(resultBlock.content)?.error; } catch { return true; }
        })();
        const row = document.createElement("div");
        row.className = "tool-call-row";
        const el = document.createElement("details");
        el.className = "tool-call" + (toolOk ? "" : " error");
        el.innerHTML = `
          <summary>🔧 ${escapeHtml(block.name)} <span class="status" style="color:var(--${toolOk ? "success" : "error"}-color,${toolOk ? "#4caf50" : "#f44336"})">${toolOk ? "✓" : "✗"}</span></summary>
          <div class="body"><pre>${escapeHtml(JSON.stringify(block.input, null, 2))}</pre></div>
        `;
        row.appendChild(el);
        container.appendChild(row);

        // If this tool_use produced a pending change, render it right
        // after the tool chip so it lands at the right spot in the chat.
        const match = pendingByToolUse[block.id];
        if (match && !match._rendered) {
          this._renderChip(container, match);
          match._rendered = true;
        }
      }
    }
  }

  // --- Changes: sidebar (desktop) / bottom sheet (phone) + chips in the chat --

  _resetChangesState() {
    this._selChangeId = null;
    this._sideTab = null;
    this._diffMode = "diff";
    this._unfolded = new Set();
    this._autoSelect = true;
    this._busyChangeId = null;
  }

  // Open = pending and the latest proposal for its target.
  _openPendingChanges() {
    const all = this._activeSession?.pending_changes || [];
    const latest = {};
    for (const c of all) latest[targetKeyFor(c)] = c.id;
    return all.filter(
      (c) => (c.status || "pending") === "pending" && latest[targetKeyFor(c)] === c.id
    );
  }

  // pending (open) | accepted | rejected | reverted | superseded
  _changeState(change, openIds = new Set(this._openPendingChanges().map((c) => c.id))) {
    const status = change.status || "pending";
    if (status !== "pending") return status;
    return openIds.has(change.id) ? "open" : "superseded";
  }

  _setSheet(open) {
    open = !!open && !!this._narrow;
    if (open && !this._sheetOpen && !this._sheetPushed) {
      history.pushState({ ...history.state, claudeChatSheet: true }, "", location.href);
      this._sheetPushed = true;
    }
    this._sheetOpen = open;
    this.toggleAttribute("data-sheet", open);
    // Closed by ×, scrim, Esc or "Show in chat": drop the entry we pushed so
    // no dangling history step is left behind.
    if (!open && this._sheetPushed) {
      this._sheetPushed = false;
      if (history.state?.claudeChatSheet) history.back();
    }
  }

  // Select (expand) a change in the sidebar; on the phone open the sheet.
  _pickChange(id, { fromChip = false } = {}) {
    const change = (this._activeSession?.pending_changes || []).find((c) => c.id === id);
    if (!change) return;
    const isOpen = this._changeState(change) === "open";
    if (!fromChip && this._selChangeId === id) {
      this._selChangeId = null;  // click on the expanded header collapses it
    } else {
      this._selChangeId = id;
      this._sideTab = isOpen ? "open" : "done";
      this._diffMode = "diff";
    }
    this._autoSelect = false;
    this._renderChanges();
    if (fromChip) this._setSheet(true);
    const item = this.shadowRoot.querySelector(`.ch-item[data-id="${cssEscape(id)}"]`);
    if (item && fromChip) requestAnimationFrame(() => item.scrollIntoView({ block: "nearest" }));
  }

  _onChangesClick(e) {
    const b = e.target.closest("[data-act]");
    if (!b || b.disabled) return;
    const id = b.dataset.id;
    switch (b.dataset.act) {
      case "pick": this._pickChange(id); break;
      case "tab": {
        this._sideTab = b.dataset.tab;
        this._selChangeId = this._changesForTab(this._sideTab)[0]?.id || null;
        this._diffMode = "diff";
        this._renderChanges();
        break;
      }
      case "mode": this._diffMode = b.dataset.mode; this._renderChanges(); break;
      case "unfold": this._unfolded.add(b.dataset.key); this._renderChanges(); break;
      case "apply": this._actOnChange("apply", id); break;
      case "reject": this._actOnChange("reject", id); break;
      case "undo": this._actOnChange("undo", id); break;
      case "apply-all": this._approveAll(this._openPendingChanges()); break;
      case "jump": this._jumpToChange(id); break;
    }
  }

  _changesForTab(tab) {
    const open = this._openPendingChanges();
    if (tab === "open") return open;
    return (this._activeSession?.pending_changes || []).filter((c) => !open.includes(c));
  }

  // Apply / Reject / Undo from the sidebar. After Apply/Reject the next open
  // change expands; when none is left, the Done tab shows the one just handled.
  async _actOnChange(action, id) {
    const before = this._openPendingChanges();
    const idx = before.findIndex((c) => c.id === id);
    this._busyChangeId = id;
    this._renderChanges();
    try {
      if (action === "apply") await this._approveChange(id);
      else if (action === "reject") await this._rejectChange(id);
      else await this._revertChange(id);
    } finally {
      this._busyChangeId = null;
    }
    const open = this._openPendingChanges();
    const stillOpen = open.some((c) => c.id === id);
    if (action !== "undo" && !stillOpen) {
      if (open.length) {
        this._sideTab = "open";
        this._selChangeId = open[Math.min(Math.max(idx, 0), open.length - 1)].id;
      } else {
        this._sideTab = "done";
        this._selChangeId = id;
      }
      this._diffMode = "diff";
    }
    this._renderChanges();
  }

  _renderChanges() {
    const tabsEl = this.shadowRoot.querySelector("#changes-tabs");
    const itemsEl = this.shadowRoot.querySelector("#changes-items");
    if (!tabsEl || !itemsEl) return;
    const all = this._activeSession?.pending_changes || [];
    const open = this._openPendingChanges();
    const openIds = new Set(open.map((c) => c.id));
    const doneCount = all.length - open.length;

    if (!this._sideTab) this._sideTab = open.length || !doneCount ? "open" : "done";
    if (this._selChangeId && !all.some((c) => c.id === this._selChangeId)) this._selChangeId = null;
    const shown = this._changesForTab(this._sideTab);
    if (this._autoSelect && shown.length) {
      this._selChangeId = shown[0].id;
      this._autoSelect = false;
    }

    tabsEl.innerHTML = `
      <button class="tab" data-act="tab" data-tab="open" aria-pressed="${this._sideTab === "open"}">Open ${open.length}</button>
      <button class="tab" data-act="tab" data-tab="done" aria-pressed="${this._sideTab === "done"}">Done ${doneCount}</button>
      ${this._sideTab === "open" && open.length > 1 ? '<button class="link apply-all" data-act="apply-all">Apply all</button>' : ""}`;

    const scrollTop = itemsEl.scrollTop;
    const sameSession = itemsEl.dataset.session === (this._activeSessionId || "");
    itemsEl.dataset.session = this._activeSessionId || "";
    if (!shown.length) {
      itemsEl.innerHTML = `<div class="ch-empty">${
        !this._activeSession ? "Changes Claude proposes in this chat show up here for your approval."
        : this._sideTab === "open" ? "Nothing open. New proposals show up here."
        : "Nothing applied or rejected yet."}</div>`;
    } else {
      itemsEl.innerHTML = shown.map((c) => this._changeItemHtml(c, this._changeState(c, openIds))).join("");
    }
    if (sameSession) itemsEl.scrollTop = scrollTop;

    // Chips: mirror the selection; phone bar: count of open changes.
    this.shadowRoot.querySelectorAll("#messages .chip").forEach((chip) => {
      chip.classList.toggle("sel", chip.dataset.changeId === this._selChangeId);
    });
    const bar = this.shadowRoot.querySelector("#changes-bar");
    if (bar) {
      bar.hidden = !open.length;
      bar.innerHTML = `● ${open.length} ${open.length === 1 ? "change" : "changes"} waiting<span>view</span>`;
    }
    if (this._sheetOpen && !all.length) this._setSheet(false);
  }

  _changeItemHtml(change, state) {
    const id = escapeHtml(change.id);
    const sel = change.id === this._selChangeId;
    const model = changeDiffModel(change);
    const head = `
      <button class="ch-head" data-act="pick" data-id="${id}" aria-expanded="${sel}">
        <span class="ch-ico ${stateClass(state)}">${kindIcon(change.kind)}</span>
        <span class="ch-text"><b>${escapeHtml(displayTitle(change))}</b><span>${escapeHtml(kindTitle(change.kind))}</span></span>
        <span class="ch-right"><span class="pill ${stateClass(state)}">${STATE_PILL[state]}</span>${statHtml(model)}</span>
      </button>`;
    if (!sel) return `<div class="ch-item" data-id="${id}">${head}</div>`;

    const highlights = Array.isArray(change.highlights) ? change.highlights : [];
    const what = highlights.length
      ? `<ul class="what">${highlights.map(highlightHtml).join("")}</ul>`
      : (change.summary ? `<p class="ch-summary">${escapeHtml(change.summary)}</p>` : "");
    let body;
    if (model) {
      const modes = model.add && model.del
        ? `<div class="mode">${[["diff", "Diff"], ["before", "Before"], ["after", "After"]].map(([k, l]) =>
          `<button data-act="mode" data-mode="${k}" aria-pressed="${this._diffMode === k}">${l}</button>`).join("")}</div>`
        : "";
      const mode = model.add && model.del ? this._diffMode : "diff";
      body = `${modes}<div class="diff"><div class="diff-lines">${diffLinesHtml(model, mode, this._unfolded, change.id)}</div></div>`;
    } else {
      body = payloadHtml(change);
    }
    const busy = this._busyChangeId === change.id ? "disabled" : "";
    const actions =
      state === "open"
        ? `<button class="btn ok" data-act="apply" data-id="${id}" ${busy}>Apply</button>
           <button class="btn" data-act="reject" data-id="${id}" ${busy}>Reject</button>`
        : state === "accepted" && change.undo
          ? `<button class="btn" data-act="undo" data-id="${id}" ${busy}>↩ Undo</button>`
          : "";
    return `<div class="ch-item sel" data-id="${id}">${head}
      <div class="ch-det">
        ${what}
        ${body}
        <div class="ch-foot">${actions}<button class="link jump" data-act="jump" data-id="${id}">Show in chat</button></div>
      </div></div>`;
  }

  _renderChip(container, change) {
    const state = this._changeState(change);
    const model = changeDiffModel(change);
    const chip = document.createElement("button");
    chip.className = `chip st-done-${state}` + (change.id === this._selChangeId ? " sel" : "");
    chip.dataset.changeId = change.id;
    chip.innerHTML = `
      <span class="ch-ico ${stateClass(state)}">${kindIcon(change.kind)}</span>
      <span class="chip-text"><b>${escapeHtml(displayTitle(change))}</b>
        <span>${escapeHtml(kindTitle(change.kind))} · ${STATE_CHIP[state]}</span></span>
      ${statHtml(model)}`;
    container.appendChild(chip);
  }

  _jumpToChange(changeId) {
    // Phone: the sheet covers the chat — close it. Desktop: the sidebar
    // sits next to the chat and stays.
    if (this._sheetOpen) this._setSheet(false);
    const chip = this.shadowRoot.querySelector(`#messages .chip[data-change-id="${cssEscape(changeId)}"]`);
    if (!chip) return;
    chip.scrollIntoView({ block: "center", behavior: "smooth" });
    chip.classList.remove("flash");
    void chip.offsetWidth;
    chip.classList.add("flash");
  }

  async _approveAll(changes) {
    if (!confirm(`Apply all ${changes.length} pending changes?`)) return;
    const failed = [];
    for (const c of changes) {
      try {
        await this._send("claude_chat/approve_change", {
          session_id: this._activeSessionId,
          change_id: c.id,
        });
      } catch (err) {
        failed.push(`${displayTitle(c)}: ${err.message}`);
      }
    }
    await this._selectSession(this._activeSessionId);
    if (!this._openPendingChanges().length) {
      this._sideTab = "done";
      this._selChangeId = null;
      this._renderChanges();
    }
    if (failed.length) alert("Some changes failed:\n" + failed.join("\n"));
  }
}

const STATE_PILL = { open: "Open", accepted: "Applied", rejected: "Rejected", reverted: "Undone", superseded: "Superseded" };
const STATE_CHIP = {
  open: "waiting for approval", accepted: "applied", rejected: "rejected",
  reverted: "undone", superseded: "superseded",
};

function stateClass(state) {
  return `st-${state}`;
}

function cssEscape(s) {
  return window.CSS?.escape ? CSS.escape(s) : String(s).replace(/["\\]/g, "\\$&");
}

// Title: the backend's plain-language display_title, else derived.
function displayTitle(change) {
  return change.display_title || changeTitle(change);
}

function highlightValue(v) {
  return `<code>${escapeHtml(typeof v === "object" ? JSON.stringify(v) : String(v))}</code>`;
}

// {label, before, after} → "label: before → after" / "removed" / "added".
function highlightHtml(h) {
  const label = escapeHtml(h?.label ?? "");
  const before = h?.before, after = h?.after;
  let what;
  if (after == null && before == null) what = "";
  else if (after == null) what = `removed (${highlightValue(before)})`;
  else if (before == null) what = `added (${highlightValue(after)})`;
  else what = `${highlightValue(before)} <span class="arr">→</span> ${highlightValue(after)}`;
  return `<li>${label}${what ? `: ${what}` : ""}</li>`;
}

function statHtml(model) {
  if (!model || (!model.add && !model.del)) return "";
  return `<span class="stat">${model.add ? `<span class="p">+${model.add}</span>` : ""}${
    model.add && model.del ? " " : ""}${model.del ? `<span class="m">−${model.del}</span>` : ""}</span>`;
}

// Kinds without a diff: a small plain-text box.
function payloadHtml(change) {
  const p = change.payload || {};
  let text = "";
  if (change.kind === "service_call") {
    const target = p.target && Object.keys(p.target).length ? `\nTarget: ${JSON.stringify(p.target)}` : "";
    const data = p.service_data && Object.keys(p.service_data).length
      ? `\nData: ${JSON.stringify(p.service_data, null, 2)}` : "";
    text = `${p.domain}.${p.service}${target}${data}`;
  } else if (change.kind === "config_entry_action") {
    text = `${p.action} → ${p.title} (${p.domain})`;
  } else if (change.kind === "repair_ignore") {
    text = `${p.ignore ? "Ignore" : "Un-ignore"}: ${p.domain} / ${p.title || p.issue_id}`;
  } else if (change.kind === "dashboard_create" && !p.config) {
    text = `New empty dashboard: /${p.url_path}`;
  } else if (change.kind === "resource_add") {
    text = `${p.res_type}: ${p.url}`;
  } else if (change.kind === "app_repository_add") {
    text = `Add app repository: ${p.url}`;
  } else if (change.kind === "app_install") {
    text = `Install app: ${p.name} (${p.slug}) ${p.version || ""}`.trim();
  } else if (change.kind === "app_action") {
    text = `${p.action} → ${p.name} (${p.slug})`;
  } else if (change.kind === "hacs_repository_add") {
    text = `Add HACS repository: ${p.repository} (${p.category})`;
  } else if (change.kind === "hacs_download") {
    text = `${p.add_repository ? "Add + download" : "Download"}: ${p.repository} (${p.category})`
      + `${p.version ? ` @ ${p.version}` : ""}`
      + `${p.category === "integration" ? "\nRestart Home Assistant afterwards." : ""}`;
  } else if (p.yaml) {
    text = p.yaml;
  }
  return text ? `<div class="service-payload">${escapeHtml(text)}</div>` : "";
}

// --- diff model ---------------------------------------------------------------
// {lines: [{t: "a"|"d"|"c"|"gap", text, html, n}], add, del} or null.
// Source preference: diff_yaml → diff (JSON) → the YAML of a create (all
// added) / delete (all removed) → new file content.
const _diffCache = new WeakMap();

function changeDiffModel(change) {
  if (_diffCache.has(change)) return _diffCache.get(change);
  const p = change.payload || {};
  let model = null;
  if (change.diff_yaml) model = parseUnifiedDiff(change.diff_yaml);
  else if (change.diff) model = parseUnifiedDiff(change.diff);
  else if (/_create$/.test(change.kind) && p.yaml) model = wholeText(p.yaml, "a");
  else if ((/_delete$/.test(change.kind) || change.kind === "entity_remove") && p.yaml) model = wholeText(p.yaml, "d");
  else if (change.kind === "file_write" && p.content) {
    const text = p.content.length > 4000 ? p.content.slice(0, 4000) + "\n… (truncated)" : p.content;
    model = wholeText(text, "a");
  }
  if (model) markWordChanges(model.lines);
  _diffCache.set(change, model);
  return model;
}

function wholeText(text, t) {
  const lines = text.replace(/\n$/, "").split("\n").map((l) => ({ t, text: l }));
  return { lines, add: t === "a" ? lines.length : 0, del: t === "d" ? lines.length : 0 };
}

function parseUnifiedDiff(text) {
  const lines = [];
  let add = 0, del = 0, inHunk = false, prevEnd = null;
  for (const raw of text.replace(/\n$/, "").split("\n")) {
    const line = raw.replace(/\r$/, "");
    if (!inHunk && /^(---|\+\+\+)( |$)/.test(line)) continue;  // file headers
    const h = /^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@/.exec(line);
    if (h) {
      inHunk = true;
      const start = +h[1], len = h[2] === undefined ? 1 : +h[2];
      const gap = prevEnd === null ? start - 1 : start - prevEnd;
      if (gap > 0) lines.push({ t: "gap", n: gap });
      prevEnd = start + Math.max(len, 1);
      continue;
    }
    if (line.startsWith("\\")) continue;  // "\ No newline at end of file"
    if (line[0] === "+") { lines.push({ t: "a", text: line.slice(1) }); add++; }
    else if (line[0] === "-") { lines.push({ t: "d", text: line.slice(1) }); del++; }
    else lines.push({ t: "c", text: line.startsWith(" ") ? line.slice(1) : line });
  }
  return { lines, add, del };
}

// Pair each run of removed lines with the added run right after it (i-th
// with i-th) and mark the words that differ.
function markWordChanges(lines) {
  for (let i = 0; i < lines.length;) {
    if (lines[i].t !== "d") { i++; continue; }
    let j = i;
    while (j < lines.length && lines[j].t === "d") j++;
    let k = j;
    while (k < lines.length && lines[k].t === "a") k++;
    const pairs = Math.min(j - i, k - j);
    for (let n = 0; n < pairs; n++) {
      const [a, b] = wordDiff(lines[i + n].text, lines[j + n].text);
      lines[i + n].html = a;
      lines[j + n].html = b;
    }
    i = k;
  }
}

const TOKEN_RE = /\s+|[\p{L}\p{N}_]+|[^\s\p{L}\p{N}_]/gu;

function wordDiff(a, b) {
  const ta = a.match(TOKEN_RE) || [], tb = b.match(TOKEN_RE) || [];
  const n = ta.length, m = tb.length;
  if (!n || !m || n * m > 40000) return [escapeHtml(a), escapeHtml(b)];
  const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = ta[i] === tb[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const keepA = new Array(n).fill(false), keepB = new Array(m).fill(false);
  for (let i = 0, j = 0; i < n && j < m;) {
    if (ta[i] === tb[j]) { keepA[i] = keepB[j] = true; i++; j++; }
    else if (dp[i + 1][j] >= dp[i][j + 1]) i++;
    else j++;
  }
  // Nothing in common but whitespace: the line background says enough.
  const common = ta.some((t, i) => keepA[i] && /\S/.test(t));
  if (!common) return [escapeHtml(a), escapeHtml(b)];
  return [markTokens(ta, keepA), markTokens(tb, keepB)];
}

function markTokens(tokens, keep) {
  const marked = tokens.map((_, i) => !keep[i]);
  const ws = (i) => !/\S/.test(tokens[i]);
  // Whitespace between two marked words joins them; at the edges it doesn't.
  for (let i = 0; i < tokens.length; i++) {
    if (!ws(i)) continue;
    const prev = i > 0 && marked[i - 1] && !ws(i - 1);
    const next = i < tokens.length - 1 && marked[i + 1];
    marked[i] = prev && next;
  }
  let out = "", open = false;
  tokens.forEach((t, i) => {
    if (marked[i] && !open) { out += "<mark>"; open = true; }
    if (!marked[i] && open) { out += "</mark>"; open = false; }
    out += escapeHtml(t);
  });
  return open ? out + "</mark>" : out;
}

// Diff mode: +/− gutter and word marks. Before/After: only the old/new side.
// Unchanged runs longer than 6 lines fold into a "⋯ N unchanged lines" button.
function diffLinesHtml(model, mode, unfolded, changeId) {
  const lines = model.lines.filter((l) => (mode === "before" ? l.t !== "a" : mode === "after" ? l.t !== "d" : true));
  const row = (l) => {
    if (l.t === "gap") return `<div class="gap">⋯ ${l.n} unchanged ${l.n === 1 ? "line" : "lines"}</div>`;
    const cls = mode === "diff" ? (l.t === "a" ? " a" : l.t === "d" ? " d" : "") : "";
    const sign = mode === "diff" ? (l.t === "a" ? "+" : l.t === "d" ? "−" : "") : "";
    const html = mode === "diff" && l.html != null ? l.html : escapeHtml(l.text);
    return `<div class="ln${cls}"><i>${sign}</i><span>${html || " "}</span></div>`;
  };
  const out = [];
  for (let i = 0; i < lines.length;) {
    if (lines[i].t !== "c") { out.push(row(lines[i])); i++; continue; }
    let j = i;
    while (j < lines.length && lines[j].t === "c") j++;
    const run = lines.slice(i, j);
    const head = i === 0 || lines[i - 1].t === "gap" ? 0 : 3;
    const tail = j === lines.length || lines[j].t === "gap" ? 0 : 3;
    const key = `${changeId}:${mode}:${i}`;
    if (run.length > 6 && run.length - head - tail >= 2 && !unfolded.has(key)) {
      const hidden = run.length - head - tail;
      out.push(...run.slice(0, head).map(row));
      out.push(`<button class="fold" data-act="unfold" data-key="${escapeHtml(key)}">⋯ ${hidden} unchanged lines</button>`);
      out.push(...run.slice(run.length - tail).map(row));
    } else {
      out.push(...run.map(row));
    }
    i = j;
  }
  return out.join("");
}

// Inline mdi-style glyph per kind of change.
const KIND_ICONS = {
  dashboard: "M13,3V9H21V3M13,21H21V11H13M3,21H11V15H3M3,13H11V3H3V13Z",
  automation: "M12,2A2,2 0 0,1 14,4C14,4.74 13.6,5.39 13,5.73V7H14A7,7 0 0,1 21,14H22A1,1 0 0,1 23,15V18A1,1 0 0,1 22,19H21V20A2,2 0 0,1 19,22H5A2,2 0 0,1 3,20V19H2A1,1 0 0,1 1,18V15A1,1 0 0,1 2,14H3A7,7 0 0,1 10,7H11V5.73C10.4,5.39 10,4.74 10,4A2,2 0 0,1 12,2M7.5,13A2.5,2.5 0 0,0 5,15.5A2.5,2.5 0 0,0 7.5,18A2.5,2.5 0 0,0 10,15.5A2.5,2.5 0 0,0 7.5,13M16.5,13A2.5,2.5 0 0,0 14,15.5A2.5,2.5 0 0,0 16.5,18A2.5,2.5 0 0,0 19,15.5A2.5,2.5 0 0,0 16.5,13Z",
  script: "M8,3A2,2 0 0,0 6,5V9A2,2 0 0,1 4,11H3V13H4A2,2 0 0,1 6,15V19A2,2 0 0,0 8,21H10V19H8V14A2,2 0 0,0 6,12A2,2 0 0,0 8,10V5H10V3M16,3A2,2 0 0,1 18,5V9A2,2 0 0,0 20,11H21V13H20A2,2 0 0,0 18,15V19A2,2 0 0,1 16,21H14V19H16V14A2,2 0 0,1 18,12A2,2 0 0,1 16,10V5H14V3H16Z",
  scene: "M12,2L14.4,9.6L22,12L14.4,14.4L12,22L9.6,14.4L2,12L9.6,9.6Z",
  helper: "M17,7H7A5,5 0 0,0 2,12A5,5 0 0,0 7,17H17A5,5 0 0,0 22,12A5,5 0 0,0 17,7M17,15A3,3 0 0,1 14,12A3,3 0 0,1 17,9A3,3 0 0,1 20,12A3,3 0 0,1 17,15Z",
  entity: "M11,13.5V21.5H3V13.5H11M12,2L17.5,11H6.5L12,2M17.5,13C20,13 22,15 22,17.5C22,20 20,22 17.5,22C15,22 13,20 13,17.5C13,15 15,13 17.5,13Z",
  service: "M11,15H6L13,1V9H18L11,23V15Z",
  file: "M13,9V3.5L18.5,9M6,2C4.89,2 4,2.89 4,4V20A2,2 0 0,0 6,22H18A2,2 0 0,0 20,20V8L14,2H6Z",
  integration: "M20.5,11H19V7C19,5.89 18.1,5 17,5H13V3.5A2.5,2.5 0 0,0 10.5,1A2.5,2.5 0 0,0 8,3.5V5H4A2,2 0 0,0 2,7V10.8H3.5C5,10.8 6.2,12 6.2,13.5C6.2,15 5,16.2 3.5,16.2H2V20A2,2 0 0,0 4,22H7.8V20.5C7.8,19 9,17.8 10.5,17.8C12,17.8 13.2,19 13.2,20.5V22H17A2,2 0 0,0 19,20V16H20.5A2.5,2.5 0 0,0 23,13.5A2.5,2.5 0 0,0 20.5,11Z",
  label: "M5.5,7A1.5,1.5 0 0,1 4,5.5A1.5,1.5 0 0,1 5.5,4A1.5,1.5 0 0,1 7,5.5A1.5,1.5 0 0,1 5.5,7M21.41,11.58L12.41,2.58C12.05,2.22 11.55,2 11,2H4C2.89,2 2,2.89 2,4V11C2,11.55 2.22,12.05 2.59,12.41L11.58,21.41C11.95,21.77 12.45,22 13,22C13.55,22 14.05,21.77 14.41,21.41L21.41,14.41C21.78,14.05 22,13.55 22,13C22,12.44 21.77,11.94 21.41,11.58Z",
  area: "M10,20V14H14V20H19V12H22L12,3L2,12H5V20H10Z",
  package: "M5.12,5L5.93,4H17.93L18.87,5M12,17.5L6.5,12H10V10H14V12H17.5L12,17.5M20.54,5.23L19.15,3.55C18.88,3.21 18.47,3 18,3H6C5.53,3 5.12,3.21 4.84,3.55L3.46,5.23C3.17,5.57 3,6 3,6.5V19A2,2 0 0,0 5,21H19A2,2 0 0,0 21,19V6.5C21,6 20.83,5.57 20.54,5.23Z",
  edit: "M20.71,7.04C21.1,6.65 21.1,6 20.71,5.63L18.37,3.29C18,2.9 17.35,2.9 16.96,3.29L15.12,5.12L18.87,8.87M3,17.25V21H6.75L17.81,9.93L14.06,6.18L3,17.25Z",
};

function kindIcon(kind = "") {
  const key =
    kind.startsWith("dashboard") ? "dashboard"
    : kind.startsWith("automation") ? "automation"
    : kind.startsWith("script") ? "script"
    : kind.startsWith("scene") ? "scene"
    : kind.startsWith("helper") ? "helper"
    : kind.startsWith("entity") || kind.startsWith("device") ? "entity"
    : kind === "service_call" ? "service"
    : kind === "file_write" ? "file"
    : kind === "resource_add" || kind === "config_entry_action" ? "integration"
    : kind.startsWith("label") ? "label"
    : kind.startsWith("area") || kind.startsWith("floor") ? "area"
    : kind.startsWith("app_") || kind.startsWith("hacs_") ? "package"
    : "edit";
  return `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${KIND_ICONS[key]}"/></svg>`;
}

function targetKeyFor(change) {
  const p = change.payload || {};
  switch (change.kind) {
    case "dashboard_update":
      return `dashboard:${p.url_path || ""}`;
    // Mirrors dashboard_target_key in Python (separate from content updates).
    case "dashboard_create":
    case "dashboard_meta_update":
    case "dashboard_delete":
      return `dashboard_meta:${p.url_path || ""}`;
    case "automation_update":
    case "automation_delete":
      return `automation:${p.automation_id || ""}`;
    case "automation_create":
      return `automation_create:${p.config?.alias || change.id}`;
    case "script_create":
    case "script_update":
    case "script_delete":
      return `script:${p.script_id || ""}`;
    case "scene_create":
      return `scene_create:${p.config?.name || change.id}`;
    case "scene_update":
    case "scene_delete":
      return `scene:${p.scene_id || ""}`;
    case "entity_update":
    case "entity_remove":
      return `entity:${p.entity_id || ""}`;
    case "helper_create":
      return `helper_create:${p.domain}:${p.config?.name || change.id}`;
    case "helper_update":
    case "helper_delete":
      return `helper:${p.entity_id || ""}`;
    case "file_write":
      return `file:${p.path || ""}`;
    case "resource_add":
      return `resource:${p.url || ""}`;
    case "service_call":
      return `service:${p.domain}.${p.service}:${JSON.stringify(p.target || {})}`;
    case "device_update":
      return `device:${p.device_id || ""}`;
    case "config_entry_action":
      return `config_entry:${p.entry_id || ""}`;
    case "repair_ignore":
      return `repair:${p.domain || ""}:${p.issue_id || ""}`;
    // Mirrors app_target_key / hacs_target_key in Python.
    case "app_repository_add":
      return `app_repository:${normAppUrl(p.url)}`;
    case "app_install":
    case "app_action":
      return `app:${p.slug || ""}`;
    case "hacs_repository_add":
      return `hacs_repository:${String(p.repository || "").toLowerCase()}`;
    case "hacs_download":
      return `hacs_download:${String(p.repository || "").toLowerCase()}`;
    default: {
      // area_* / floor_* / label_* — mirrors registry_target_key in Python.
      const m = /^(area|floor|label)_(create|update|delete)$/.exec(change.kind);
      if (m) {
        return m[2] === "create"
          ? `${m[1]}_create:${p.fields?.name || change.id}`
          : `${m[1]}:${p.item_id || ""}`;
      }
    }
      return change.id;
  }
}

// --- helpers ----------------------------------------------------------------

// Same as _norm_url in app_tools.py.
function normAppUrl(url) {
  const u = String(url || "").trim().replace(/\/+$/, "");
  return u.endsWith(".git") ? u.slice(0, -4) : u;
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatDate(epochSec) {
  if (!epochSec) return "";
  const d = new Date(epochSec * 1000);
  const now = new Date();
  if (d.toDateString() === now.toDateString()) {
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }
  return d.toLocaleDateString();
}

function lastUserMessageIndex(messages) {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role === "user" && !(m.content || []).some((b) => b.type === "tool_result")) return i;
  }
  return -1;
}

function formatCost(usd) {
  if (usd == null) return "";
  if (usd < 0.01) return "< $0.01";
  return `≈ $${usd < 10 ? usd.toFixed(2) : usd.toFixed(1)}`;
}

function groupForDate(epochSec) {
  if (!epochSec) return "Older";
  const d = new Date(epochSec * 1000);
  const now = new Date();
  if (d.toDateString() === now.toDateString()) return "Today";
  const days = (now - d) / 86400000;
  if (days < 7) return "This week";
  if (days < 31) return "This month";
  return "Older";
}

// Short name of what a change targets (fallback when there's no display_title).
function changeTitle(change) {
  const p = change.payload || {};
  return (
    p.device_name || p.item_name || p.fields?.name || p.title
    || p.config?.alias || p.config?.name
    || p.entity_id || p.automation_id || p.script_id || p.scene_id
    || p.name || p.repository
    || p.url_path || p.path || p.url
    || (p.service ? `${p.domain}.${p.service}` : "")
    || change.summary || change.kind
  );
}

// "Pending: update scene" → "Update scene".
function kindTitle(kind) {
  return labelForKind(kind)
    .replace(/^Pending(: | )/, "")
    .replace(/^./, (c) => c.toUpperCase());
}

function labelForKind(kind) {
  if (kind === "dashboard_update") return "Pending dashboard change";
  if (kind === "dashboard_create") return "Pending: create dashboard";
  if (kind === "dashboard_meta_update") return "Pending: update dashboard settings";
  if (kind === "dashboard_delete") return "Pending: delete dashboard";
  if (kind === "service_call") return "Pending service call";
  if (kind === "automation_create") return "Pending: create automation";
  if (kind === "automation_update") return "Pending: update automation";
  if (kind === "automation_delete") return "Pending: delete automation";
  if (kind === "script_create") return "Pending: create script";
  if (kind === "script_update") return "Pending: update script";
  if (kind === "script_delete") return "Pending: delete script";
  if (kind === "scene_create") return "Pending: create scene";
  if (kind === "scene_update") return "Pending: update scene";
  if (kind === "scene_delete") return "Pending: delete scene";
  if (kind === "entity_update") return "Pending: update entity settings";
  if (kind === "entity_remove") return "Pending: remove stale entity";
  if (kind === "helper_create") return "Pending: create helper";
  if (kind === "helper_update") return "Pending: update helper";
  if (kind === "helper_delete") return "Pending: delete helper";
  if (kind === "file_write") return "Pending: write file (www)";
  if (kind === "resource_add") return "Pending: add Lovelace resource";
  if (kind === "device_update") return "Pending: update device";
  if (kind === "config_entry_action") return "Pending: integration action";
  if (kind === "repair_ignore") return "Pending: ignore repair";
  if (kind === "app_repository_add") return "Pending: add app repository";
  if (kind === "app_install") return "Pending: install app";
  if (kind === "app_action") return "Pending: app action";
  if (kind === "hacs_repository_add") return "Pending: add HACS repository";
  if (kind === "hacs_download") return "Pending: HACS download";
  const m = /^(area|floor|label)_(create|update|delete)$/.exec(kind);
  if (m) return `Pending: ${m[2]} ${m[1]}`;
  return "Pending change: " + kind;
}

function renderMarkdown(text) {
  if (!text) return "";
  if (window.marked && typeof window.marked.parse === "function") {
    try {
      return window.marked.parse(text, { breaks: true, gfm: true });
    } catch (e) {
      console.warn("marked failed", e);
    }
  }
  return escapeHtml(text).replace(/\n/g, "<br>");
}

if (!customElements.get("claude-chat-panel")) customElements.define("claude-chat-panel", ClaudeChatPanel);
