# Vendored from chrome-agent v0.5.7 (https://github.com/captivus/chrome-agent).
# Copyright (c) 2026 Corey Gallon.
# SPDX-License-Identifier: MIT
# See /NOTICE for the full vendoring notice.
#
# Split out of supervisor.py in this project.

"""The window marker's page scripts, built once per supervised instance.

Two scripts mark an agent-driven window: a tab title prefixed with the instance
name, and a colored border with a corner badge that follows the
``window_border`` user setting. A third removes the border. The supervisor
installs them; this module only builds their sources, so it does no I/O.
"""

import hashlib
import json
from dataclasses import dataclass

# How close (CSS px) the pointer must come to the corner badge for it to fade
# out, so moving the mouse toward whatever the badge covers reveals it.
BADGE_YIELD_PX = 48

# Curated palette of vivid, well-separated colors, each dark enough for white
# badge text. A fixed palette (vs. a continuous hue) avoids deceptively-similar
# colors for different instances -- two instances are either an obvious match
# or obviously different, never a near-match that reads as the same.
_PALETTE = (
    "#d11149",  # crimson
    "#c2185b",  # pink
    "#7b1fa2",  # purple
    "#512da8",  # deep purple
    "#303f9f",  # indigo
    "#1976d2",  # blue
    "#0277bd",  # light blue
    "#00838f",  # cyan
    "#00695c",  # teal
    "#2e7d32",  # green
    "#e65100",  # orange
    "#d84315",  # deep orange
    "#5d4037",  # brown
    "#455a64",  # blue grey
)


def derive_color(name: str) -> str:
    """A stable palette color for an instance name (same name, same color).

    Args:
        name: The instance name to derive a color for.
    """
    digest = int(hashlib.md5(name.encode()).hexdigest(), 16)
    return _PALETTE[digest % len(_PALETTE)]


@dataclass(frozen=True)
class BorderIds:
    """DOM names the border uses, derived from the instance name.

    Deterministic rather than random so a restarted supervisor can remove a
    border that an earlier supervisor process of the same instance drew.
    """

    host_id: str
    off_event: str

    @classmethod
    def for_instance(cls, name: str) -> "BorderIds":
        token = hashlib.sha256(name.encode()).hexdigest()[:12]
        return cls(host_id=f"bt-marker-{token}", off_event=f"bt-marker-off-{token}")


_TOP_FRAME_GUARD = "  try { if (window.self !== window.top) return; } catch(e) { return; }"


def build_title_script(*, name: str) -> str:
    """Build the IIFE that marks ``document.title`` with the instance name.

    A page may prepend its unread count to the marked title. Leave that title
    alone so the two observers do not keep prepending to each other's edits.
    The title getter trims the separator space when the original title is empty.

    Runs in the top document only. ``Page.addScriptToEvaluateOnNewDocument``
    evaluates the source in every frame, and only the top document's title is
    the tab title. The ``window.top`` identity comparison is permitted across
    origins; the ``try`` covers sandboxed frames where the access throws, which
    are never the top document either.

    Args:
        name: The instance name to prefix titles with.
    """
    NAME = json.dumps(name)
    return (
        "(() => {"
        f"{_TOP_FRAME_GUARD}"
        f"  var NAME={NAME};"
        "  var PREFIX = '\\uD83E\\uDD16 ' + NAME + ' \\u2014 ';"  # 🤖 NAME —
        "  var marker = PREFIX.trimEnd();"
        "  function fixTitle(){ try { var t = document.title || ''; if (!t.includes(marker)) "
        "document.title = PREFIX + t; } catch(e){} "
        "}"
        "  function watchTitle(){"
        "    fixTitle();"
        "    try {"
        "      var t = document.querySelector('title'); if (t) new "
        "MutationObserver(fixTitle).observe(t, {childList:true, characterData:true, "
        "subtree:true});"
        "      if (document.head) new MutationObserver(fixTitle).observe(document.head, "
        "{childList:true, "
        "subtree:true});"
        "    } catch(e){}"
        "  }"
        "  if (document.head || document.readyState !== 'loading') { watchTitle(); }"
        "  else { document.addEventListener('DOMContentLoaded', watchTitle); }"
        "})();"
    )


def build_border_script(*, name: str, color: str, ids: BorderIds) -> str:
    """Build the IIFE that draws the border and corner badge.

    Draws a fixed, click-through 6px border and a corner badge inside a closed
    shadow DOM on a host element, and re-draws them if the page wipes them.
    Top frame only (see ``build_title_script``). The badge covers whatever the
    page puts in its top-left corner, so it fades out while the pointer is
    within ``BADGE_YIELD_PX`` of it.

    ``ids.off_event`` dispatched on ``document`` stops the script for good:
    observers and listeners are dropped and the host removed. DOM events cross
    isolated worlds, so one dispatch from the main world stops copies running
    in the marker's isolated world too. Leaks no globals.

    Args:
        name: The instance name shown in the badge.
        color: The border and badge color.
        ids: The DOM names the border uses.
    """
    NAME = json.dumps(name)
    COLOR = json.dumps(color)
    HOST = json.dumps(ids.host_id)
    OFF = json.dumps(ids.off_event)
    return (
        "(() => {"
        f"{_TOP_FRAME_GUARD}"
        f"  var NAME={NAME}, COLOR={COLOR}, HOST_ID={HOST}, OFF={OFF};"
        f"  var YIELD_PX = {BADGE_YIELD_PX};"
        "  var badge = null, stopped = false, observers = [];"
        "  function draw(){"
        "    try {"
        "      if (stopped) return true;"
        "      if (!document.documentElement) return false;"
        "      if (document.getElementById(HOST_ID)) return true;"
        "      var host = document.createElement('div');"
        "      host.id = HOST_ID;"
        "      host.style.cssText = "
        "'position:fixed;top:0;left:0;right:0;bottom:0;z-index:2147483647;pointer-events:none;margi"
        "n:0;padding:0;border:0;background:transparent';"
        "      var html = '<div style=\"position:fixed;top:0;left:0;right:0;bottom:0;border:6px "
        "solid ' + COLOR + "
        "';box-sizing:border-box;pointer-events:none\"></div>'"
        "               + '<div style=\"position:fixed;top:0;left:0;background:' + COLOR + "
        "';color:#fff;font:600 12px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;padding:3px "
        "9px;border-bottom-right-radius:6px;pointer-events:none;white-space:nowrap;transition:opaci"
        "ty .15s ease\">\\uD83E\\uDD16 ' + NAME + "
        "'</div>';"
        "      var root = host.attachShadow ? host.attachShadow({mode:'closed'}) : host;"
        "      root.innerHTML = html;"
        "      badge = root.children[1];"
        "      document.documentElement.appendChild(host);"
        "      return true;"
        "    } catch(e){ return false; }"
        "  }"
        "  function observe(target, options, callback){ var mo = new MutationObserver(callback); "
        "observers.push(mo); mo.observe(target, options); return mo; "
        "}"
        "  function onMove(e){"
        "    if (!badge) return;"
        "    var r = badge.getBoundingClientRect();"
        "    badge.style.opacity = (e.clientX < r.right + YIELD_PX && e.clientY < r.bottom + "
        "YIELD_PX) ? '0' : "
        "'1';"
        "  }"
        "  function onLeave(){ if (badge) badge.style.opacity = '1'; }"
        "  function keepDrawn(){"
        "    try { if (document.documentElement) observe(document.documentElement, "
        "{childList:true}, function(){ if (!document.getElementById(HOST_ID)) draw(); }); } "
        "catch(e){}"
        "  }"
        "  function stop(){"
        "    stopped = true;"
        "    observers.forEach(function(o){ o.disconnect(); });"
        "    document.removeEventListener('mousemove', onMove, true);"
        "    document.removeEventListener('mouseleave', onLeave, true);"
        "    document.removeEventListener(OFF, stop);"
        "    var h = document.getElementById(HOST_ID); if (h) h.remove();"
        "  }"
        "  try {"
        "    document.addEventListener(OFF, stop);"
        "    document.addEventListener('mousemove', onMove, {capture:true, passive:true});"
        "    document.addEventListener('mouseleave', onLeave, {capture:true, passive:true});"
        "  } catch(e){}"
        "  if (!draw()) { var first = observe(document, {childList:true, subtree:true}, "
        "function(){ if (draw()) first.disconnect(); }); "
        "}"
        "  if (document.head || document.readyState !== 'loading') { keepDrawn(); }"
        "  else { document.addEventListener('DOMContentLoaded', keepDrawn); }"
        "})();"
    )


def build_border_removal(*, ids: BorderIds) -> str:
    """Build the expression that stops every border script and removes the border.

    Args:
        ids: The DOM names the border uses.
    """
    HOST = json.dumps(ids.host_id)
    OFF = json.dumps(ids.off_event)
    return (
        "(() => {"
        f"  document.dispatchEvent(new Event({OFF}));"
        f"  var h = document.getElementById({HOST}); if (h) h.remove();"
        "})();"
    )


@dataclass(frozen=True)
class MarkerScripts:
    """The marker sources for one instance, built once per supervisor."""

    title: str
    border: str
    border_removal: str

    @classmethod
    def for_instance(cls, name: str) -> "MarkerScripts":
        ids = BorderIds.for_instance(name)
        return cls(
            title=build_title_script(name=name),
            border=build_border_script(name=name, color=derive_color(name), ids=ids),
            border_removal=build_border_removal(ids=ids),
        )
