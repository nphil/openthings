// "Copy report for GitHub": one panel shared by the setup wizard and the card's settings drawer.
//
// The backend builds a finished text (private details already removed). This panel shows it in a
// read-only box, copies it, and links to a new GitHub issue. Each host keeps one controller,
// gives it a slot element with mount(), and calls start() from its own button. A host that
// re-renders its HTML just calls mount() again with the new slot: the report state survives.

export const SUPPORT_REPORT_CSS = `
  .otr-panel {
    display: flex; flex-direction: column; gap: 10px; min-width: 0;
    padding: 12px; border-radius: 12px;
    background: var(--ot-surface, #f4f6f9); border: 1px solid var(--ot-border, rgba(15, 23, 42, 0.12));
    color: var(--ot-fg, #0f172a); font-size: 13px;
  }
  .otr-panel p { margin: 0; line-height: 1.45; font-size: 13px; }
  .otr-help { color: var(--ot-muted, #475569); }
  .otr-busy { display: flex; align-items: center; gap: 10px; color: var(--ot-muted, #475569); }
  .otr-busy svg { animation: otr-rot 0.9s linear infinite; flex-shrink: 0; }
  @keyframes otr-rot { to { transform: rotate(360deg); } }
  @media (prefers-reduced-motion: reduce) { .otr-busy svg { animation: none; } }
  .otr-err {
    padding: 10px 12px; border-radius: 10px; line-height: 1.45; word-break: break-word;
    border: 1px solid var(--ot-err, #dc2626); background: var(--ot-bg, #fff);
  }
  .otr-text {
    display: block; width: 100%; max-width: 100%; height: 16.5em; resize: vertical;
    padding: 10px; border-radius: 8px; box-sizing: border-box;
    border: 1px solid var(--ot-border, rgba(15, 23, 42, 0.12));
    background: var(--ot-bg, #fff); color: var(--ot-fg, #0f172a);
    font: 12px/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    white-space: pre; overflow: auto;
  }
  .otr-text:focus { outline: 2px solid var(--ot-accent, #0284c7); outline-offset: 1px; }
  .otr-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .otr-btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px; cursor: pointer;
    min-height: 36px; padding: 0 14px; border-radius: 10px; font: inherit; font-size: 13px; font-weight: 600;
    border: 1px solid var(--ot-border, rgba(15, 23, 42, 0.12)); text-decoration: none; box-sizing: border-box;
    background: var(--ot-bg, #fff); color: var(--ot-fg, #0f172a);
  }
  .otr-btn:hover { filter: brightness(0.96); }
  .otr-btn.primary { background: var(--ot-accent-solid, #0369a1); border-color: transparent; color: #fff; }
  .otr-status { font-size: 12px; font-weight: 600; color: var(--ot-muted, #475569); min-width: 0; }
  .otr-status.ok { color: var(--ot-ok, #059669); }
  .otr-status.hint { color: var(--ot-warn, #b45309); font-weight: 500; line-height: 1.4; flex-basis: 100%; }
  @media (max-width: 560px) { .otr-text { height: 12em; } }
`;

const SPIN =
  '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-6.22-8.56"/></svg>';

function esc(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// Plain http pages have no navigator.clipboard: fall back to selecting the text and execCommand.
async function copyFromTextarea(ta, text) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_e) {
    // not allowed here (insecure page, no permission): try the old way
  }
  try {
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, text.length);
    if (document.execCommand("copy")) return true;
  } catch (_e) {
    // fall through to the manual hint
  }
  ta.focus();
  ta.select();
  ta.setSelectionRange(0, text.length);
  return false;
}

/**
 * @param {{getHass: () => any, getParams: () => Record<string, string>, wsPrefix?: string}} opts
 *   getParams returns {ble_address} (wizard) or {mac} (settings drawer); empty values are left out.
 */
export function createSupportReport({ getHass, getParams, wsPrefix = "openthings" }) {
  const st = { open: false, loading: false, error: "", markdown: "", issueUrl: "" };
  let slot = null;
  let seq = 0;
  let statusTimer = 0;

  const slotEl = () => (slot && slot.isConnected ? slot : null);

  function render() {
    const el = slotEl();
    if (!el) return;
    if (!st.open) {
      el.innerHTML = "";
      return;
    }
    const help =
      '<p class="otr-help">Names, addresses and Wi-Fi details are already removed. Read it once, then paste it into a new GitHub issue.</p>';
    if (st.loading) {
      el.innerHTML = `<div class="otr-panel" data-otr>${help}<div class="otr-busy" role="status">${SPIN}<span>Collecting the report...</span></div></div>`;
      return;
    }
    if (st.error) {
      el.innerHTML = `<div class="otr-panel" data-otr>${help}<div class="otr-err" role="alert">Could not build the report: ${esc(st.error)}</div>
        <div class="otr-actions"><button type="button" class="otr-btn" data-otr-retry>Try again</button></div></div>`;
      el.querySelector("[data-otr-retry]")?.addEventListener("click", () => start());
      return;
    }
    const link = /^https:\/\//i.test(st.issueUrl)
      ? `<a class="otr-btn" href="${esc(st.issueUrl)}" target="_blank" rel="noopener noreferrer">Open GitHub issue</a>`
      : "";
    el.innerHTML = `<div class="otr-panel" data-otr>${help}
      <textarea class="otr-text" readonly spellcheck="false" wrap="off" aria-label="Report to paste into GitHub"></textarea>
      <div class="otr-actions">
        <button type="button" class="otr-btn primary" data-otr-copy>Copy</button>
        ${link}
        <span class="otr-status" role="status" aria-live="polite"></span>
      </div></div>`;
    const ta = el.querySelector(".otr-text");
    ta.value = st.markdown;
    el.querySelector("[data-otr-copy]").addEventListener("click", async () => {
      const status = el.querySelector(".otr-status");
      const ok = await copyFromTextarea(ta, st.markdown);
      window.clearTimeout(statusTimer);
      status.className = `otr-status ${ok ? "ok" : "hint"}`;
      status.textContent = ok
        ? "Copied"
        : "Could not copy automatically. The text is selected: press Ctrl+C (Cmd+C on a Mac), or long-press it and choose Copy.";
      if (ok) statusTimer = window.setTimeout(() => { status.textContent = ""; }, 2500);
    });
  }

  async function start() {
    const hass = getHass();
    const mine = ++seq;
    st.open = true;
    st.loading = true;
    st.error = "";
    st.markdown = "";
    st.issueUrl = "";
    render();
    try {
      if (!hass) throw new Error("Home Assistant is not connected yet.");
      const params = {};
      for (const [k, v] of Object.entries(getParams() || {})) {
        if (v) params[k] = v;
      }
      const res = await hass.callWS({ type: `${wsPrefix}/support_report`, ...params });
      if (mine !== seq) return;
      if (!res || typeof res.markdown !== "string" || !res.markdown) {
        throw new Error("The hub returned an empty report.");
      }
      st.markdown = res.markdown;
      st.issueUrl = String(res.issue_url || "");
    } catch (err) {
      if (mine !== seq) return;
      st.error = String(err?.message || err?.code || err || "Unknown error");
    }
    st.loading = false;
    render();
    slotEl()?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
  }

  return {
    get isOpen() {
      return st.open;
    },
    /** Attach to a slot element (call again after the host re-renders its HTML). */
    mount(el) {
      slot = el || null;
      render();
    },
    start,
    hide() {
      seq += 1;
      st.open = false;
      st.loading = false;
      render();
    },
    toggle() {
      if (st.open) this.hide();
      else start();
    },
  };
}
