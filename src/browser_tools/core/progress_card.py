"""The progress card's page scripts: a small in-page card that says what an agent is doing.

A sign-in waits on things the page does not show, such as an email that another
service is fetching. The card names each step in the upper right of the tab.
Like the window marker it is drawn by the supervisor over CDP, inside a closed
shadow root, so no extension is installed. This module only builds the script
sources, so it does no I/O.

The card sits outside what an agent or the page works with: it takes no clicks,
is hidden from the accessibility tree a snapshot reads, and fades while the
pointer is near it, so it never keeps a person from what it covers. Its text is
set as text, never as markup.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Literal

StepState = Literal["running", "done", "failed"]

#: How close (CSS px) the pointer must come for the card to fade.
CARD_YIELD_PX = 24

#: How often a page may wipe a card before that card stays away, and how long
#: (ms) each redraw waits. The wait is what keeps a page that wipes every card
#: from looping with it; the next report starts a new card and a new count.
CARD_REDRAWS = 10
CARD_REDRAW_PAUSE_MS = 250


@dataclass(frozen=True)
class ProgressStep:
    """One line of the card."""

    text: str
    state: StepState


@dataclass(frozen=True)
class ProgressCard:
    """What one tab's card shows, and for how much longer."""

    title: str
    steps: tuple[ProgressStep, ...]
    #: Unix time at which the card goes away by itself.
    expires_at: float

    @property
    def key(self) -> str:
        """Identifies the content, so a page is not drawn on twice for one card."""
        steps = [[step.state, step.text] for step in self.steps]
        content = json.dumps([self.title, steps, self.expires_at])
        return hashlib.sha256(content.encode()).hexdigest()[:12]


def _ids(name: str) -> tuple[str, str, str]:
    """The names a card goes by in the page.

    These are the host element's id, the event that stops a running script, and
    the event that asks whether one is running for a card.

    Derived from the instance name, so a restarted supervisor can remove a card
    an earlier one drew.

    Args:
        name: The instance name.
    """
    token = hashlib.sha256(name.encode()).hexdigest()[:12]
    return f"bt-progress-{token}", f"bt-progress-off-{token}", f"bt-progress-ask-{token}"


def build_card_script(*, name: str, card: ProgressCard) -> str:
    """Build the IIFE that draws ``card``, replacing another one.

    Runs in the top document only, and does nothing in one where it already
    runs for the same card, so it can be sent again and again. It draws again
    when the page wipes its host, after a pause and only so often, so a page
    that keeps removing it is left alone. It removes itself once
    ``card.expires_at`` has passed, so a supervisor that is gone leaves no card
    behind.

    Args:
        name: The instance name the DOM names are derived from.
        card: What to show.
    """
    host_id, off_event, ask_event = _ids(name)
    data = json.dumps(
        {
            "host": host_id,
            "off": off_event,
            "ask": ask_event,
            "key": card.key,
            "yield": CARD_YIELD_PX,
            "redraws": CARD_REDRAWS,
            "pause": CARD_REDRAW_PAUSE_MS,
            "expires": card.expires_at * 1000,
            "title": card.title,
            "steps": [{"state": step.state, "text": step.text} for step in card.steps],
        }
    )
    return _CARD_TEMPLATE.replace("__DATA__", data)


def build_card_removal(*, name: str) -> str:
    """Build the expression that stops the card's script and removes the card.

    Args:
        name: The instance name the DOM names are derived from.
    """
    host_id, off_event = (json.dumps(value) for value in _ids(name)[:2])
    return (
        "(() => {"
        f"  document.dispatchEvent(new Event({off_event}));"
        f"  const h = document.getElementById({host_id}); if (h) h.remove();"
        "})();"
    )


_CARD_TEMPLATE = """(() => {
  try { if (window.self !== window.top) return; } catch (e) { return; }
  const D = __DATA__;
  const left = D.expires - Date.now();
  if (left <= 0) return;
  const ask = new CustomEvent(D.ask, {detail: D.key, cancelable: true});
  if (!document.dispatchEvent(ask)) return;
  let card = null, stopped = false, watcher = null, timer = null, again = null;
  let redraws = D.redraws;
  const el = (parent, css, text) => {
    const node = document.createElement('div');
    node.style.cssText = css;
    if (text !== undefined) node.textContent = text;
    parent.appendChild(node);
    return node;
  };
  const MARK = {
    done: ['\\u2713', '#4ade80'], failed: ['\\u2715', '#f87171'], running: ['\\u25CF', '#fbbf24'],
  };
  const draw = () => {
    if (stopped || !document.documentElement || document.getElementById(D.host)) return;
    const host = document.createElement('div');
    host.id = D.host;
    host.setAttribute('aria-hidden', 'true');
    host.style.cssText = 'all:initial;position:fixed;top:16px;right:16px;width:264px;'
      + 'z-index:2147483647;pointer-events:none';
    const root = host.attachShadow({mode: 'closed'});
    card = el(root, 'box-sizing:border-box;width:264px;padding:12px 14px;border-radius:10px;'
      + 'background:#18181b;border:1px solid #3f3f46;color:#fafafa;'
      + 'box-shadow:0 8px 24px rgba(0,0,0,.28);transition:opacity .15s ease;'
      + 'font:400 13px/20px system-ui,-apple-system,sans-serif');
    el(card, 'font-weight:600;overflow-wrap:anywhere', D.title);
    for (const step of D.steps) {
      const row = el(card, 'display:flex;gap:8px;margin-top:4px');
      const mark = el(row, 'flex:0 0 14px;text-align:center;color:' + MARK[step.state][1],
        MARK[step.state][0]);
      el(row, 'flex:1;min-width:0;overflow-wrap:anywhere;color:'
        + (step.state === 'done' ? '#a1a1aa' : '#fafafa'), step.text);
      const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      if (step.state === 'running' && !still) {
        mark.animate([{opacity: 1}, {opacity: .35}, {opacity: 1}],
          {duration: 1600, iterations: Infinity});
      }
    }
    document.documentElement.appendChild(host);
  };
  const onMove = (e) => {
    if (!card) return;
    const r = card.getBoundingClientRect();
    const near = e.clientX > r.left - D.yield && e.clientY < r.bottom + D.yield;
    card.style.opacity = near ? '0' : '1';
  };
  const onAsk = (e) => { if (e.detail === D.key) e.preventDefault(); };
  const stop = () => {
    stopped = true;
    if (watcher) watcher.disconnect();
    clearTimeout(timer);
    clearTimeout(again);
    document.removeEventListener('mousemove', onMove, true);
    document.removeEventListener(D.off, stop);
    document.removeEventListener(D.ask, onAsk);
    const h = document.getElementById(D.host);
    if (h) h.remove();
  };
  document.dispatchEvent(new Event(D.off));
  const old = document.getElementById(D.host);
  if (old) old.remove();
  document.addEventListener(D.off, stop);
  document.addEventListener(D.ask, onAsk);
  document.addEventListener('mousemove', onMove, {capture: true, passive: true});
  timer = setTimeout(stop, Math.min(left, 2147483647));
  const watch = () => {
    draw();
    watcher = new MutationObserver(() => {
      if (again !== null || redraws <= 0 || document.getElementById(D.host)) return;
      again = setTimeout(() => { again = null; redraws -= 1; draw(); }, D.pause);
    });
    watcher.observe(document.documentElement, {childList: true});
  };
  if (document.documentElement) { watch(); return; }
  const first = new MutationObserver(() => {
    if (!document.documentElement) return;
    first.disconnect();
    if (!stopped) watch();
  });
  first.observe(document, {childList: true});
})();"""


__all__ = [
    "CARD_REDRAWS",
    "CARD_REDRAW_PAUSE_MS",
    "CARD_YIELD_PX",
    "ProgressCard",
    "ProgressStep",
    "StepState",
    "build_card_removal",
    "build_card_script",
]
