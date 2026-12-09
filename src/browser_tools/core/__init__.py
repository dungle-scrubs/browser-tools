# Vendored from chrome-agent v0.5.7 (https://github.com/captivus/chrome-agent).
# Copyright (c) 2026 Corey Gallon.
# SPDX-License-Identifier: MIT
# See /NOTICE for the full vendoring notice.

"""The core of this project (registry, liveness, launcher, supervisor,
session, attach, connection, CDP client/protocol, fingerprint, domains).

Originally copied from chrome-agent; see /NOTICE and
docs/rfc/01_merge-chrome-agent-core-into-browser-tools.rfc.md. It is owned
code of this project now, linted and type-checked like the rest of it, and
fixed where a defect is.
"""
