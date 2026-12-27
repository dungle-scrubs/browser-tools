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

#: How long a card stays in the page after it was last sent there. The
#: supervisor sends it every second, so a card nobody sends any more goes away.
CARD_LEASE_SECONDS = 4.0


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


def build_card_script(*, name: str, card: ProgressCard, sent_at: float) -> str:
    """Build the IIFE that shows ``card`` in the open page for a few seconds.

    It is sent again and again while the card is wanted. A page that already
    shows this card keeps it a little longer; any other gets it, in place of an
    older one. So nothing has to be taken back: a card that is cleared, or whose
    supervisor is gone, is not sent again and removes itself. The time it may
    stay counts from ``sent_at``, so a page that was stuck and runs the script
    late does not show a card that was cleared meanwhile.

    Everything the script leaves in the page belongs to the one element it
    drew, and what it knows of that element is a property, which a copy of the
    element does not have. A page that wipes or copies it gets a new card the
    next time. A page that is left loses the card at once, or going back would
    show it again.

    Runs in the top document only.

    Args:
        name: The instance name the element's id is derived from.
        card: What to show.
        sent_at: Unix time at which the script is sent.
    """
    data = json.dumps(
        {
            "host": f"bt-progress-{hashlib.sha256(name.encode()).hexdigest()[:12]}",
            "key": card.key,
            "yield": CARD_YIELD_PX,
            "lease": CARD_LEASE_SECONDS * 1000,
            "until": min(card.expires_at, sent_at + CARD_LEASE_SECONDS) * 1000,
            "title": card.title,
            "steps": [{"state": step.state, "text": step.text} for step in card.steps],
        }
    )
    return _CARD_TEMPLATE.replace("__DATA__", data)


_CARD_TEMPLATE = """(() => {
  try { if (window.self !== window.top) return; } catch (e) { return; }
  const D = __DATA__;
  // Counted on from here by a clock nobody sets, and never for more than a lease.
  const left = Math.min(D.until - Date.now(), D.lease);
  if (left <= 0 || !document.documentElement) return;
  const until = performance.now() + left;
  const old = document.getElementById(D.host);
  if (old && old.btCard && old.btCard.key === D.key) { old.btCard.until = until; return; }
  if (old) old.remove();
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
  const host = document.createElement('div');
  host.id = D.host;
  host.btCard = {key: D.key, until};
  host.setAttribute('aria-hidden', 'true');
  host.style.cssText = 'all:initial;position:fixed;top:16px;right:16px;width:264px;'
    + 'z-index:2147483647;pointer-events:none';
  const root = host.attachShadow({mode: 'closed'});
  const card = el(root, 'box-sizing:border-box;width:264px;padding:12px 14px;border-radius:10px;'
    + 'background:#18181b;border:1px solid #3f3f46;color:#fafafa;'
    + 'box-shadow:0 8px 24px rgba(0,0,0,.28);transition:opacity .15s ease;'
    + 'font:400 13px/20px system-ui,-apple-system,sans-serif');
  el(card, 'font-weight:600;overflow-wrap:anywhere', D.title);
  const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  for (const step of D.steps) {
    const row = el(card, 'display:flex;gap:8px;margin-top:4px');
    const mark = el(row, 'flex:0 0 14px;text-align:center;color:' + MARK[step.state][1],
      MARK[step.state][0]);
    el(row, 'flex:1;min-width:0;overflow-wrap:anywhere;color:'
      + (step.state === 'done' ? '#a1a1aa' : '#fafafa'), step.text);
    if (step.state === 'running' && !still) {
      mark.animate([{opacity: 1}, {opacity: .35}, {opacity: 1}],
        {duration: 1600, iterations: Infinity});
    }
  }
  const onMove = (e) => {
    const r = card.getBoundingClientRect();
    const near = e.clientX > r.left - D.yield && e.clientY < r.bottom + D.yield;
    card.style.opacity = near ? '0' : '1';
  };
  const leave = () => {
    host.remove();
    document.removeEventListener('mousemove', onMove, true);
    window.removeEventListener('pagehide', leave);
  };
  const check = () => {
    const wait = host.btCard.until - performance.now();
    if (host.isConnected && wait > 0) setTimeout(check, wait);
    else leave();
  };
  document.addEventListener('mousemove', onMove, {capture: true, passive: true});
  window.addEventListener('pagehide', leave);
  document.documentElement.appendChild(host);
  check();
})();"""


__all__ = [
    "CARD_LEASE_SECONDS",
    "CARD_YIELD_PX",
    "ProgressCard",
    "ProgressStep",
    "StepState",
    "build_card_script",
]
