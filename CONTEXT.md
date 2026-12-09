# browser-tools - domain glossary

Canonical names for the concepts in this codebase. Architecture reviews
and code should use these terms, not ad-hoc synonyms.

The MCP front and the persistent-session stack behind it were deleted in
RFC-01 Phase 5. The nouns and modules that named them are gone from this
glossary rather than left to name code that does not exist.

## Domain nouns

- **Instance** - one running browser process tracked in the registry under
  a name derived from the working directory. Liveness is engine-aware:
  Chrome is process identity plus CDP port attribution, Camoufox is process
  identity plus a user-data-dir hold. Never PID existence alone.
- **Profile Root** - the durable directory holding every named profile,
  resolved as `$BROWSER_TOOLS_PROFILES_DIR`, else
  `$XDG_DATA_HOME/browser-tools/profiles`, else
  `~/.local/share/browser-tools/profiles`, with an empty value falling through.
  It was `/tmp/browser-tools-profiles` until RFC-01 v6, where the operating
  system deleted every login at boot. The registry stays in `/tmp`; a cleared
  registry after a reboot is self-consistent, because no browser survives one.
  Unbound Camoufox session dirs live outside the root, so nothing throwaway
  lands in durable storage.
- **Named Profile** - a login-bearing user-data-dir selected by
  `launch --profile NAME`, or by default as the Main Profile, living under the
  profile root and reused across restarts. Unaffected by headed/headless switches, viewport, or the
  directory the command runs from. At most one live instance holds a given
  profile; a second launch into it reuses that browser (Profile Reuse) when
  the holder is a Chrome instance of the same mode, and otherwise fails
  naming the holder. Deletion paths
  are constrained: the supervisor retires through the lifecycle layer and
  never removes a profile directory, and `cleanup` checks the resolved
  profile root as a path rather than trusting the registry's `profile`
  field. `profile delete NAME` is the only path that removes one, and it
  refuses a name outside the instance-name character set, a resolved path
  outside the root, and a profile a live instance holds.
- **Main Profile** - the Named Profile `main`, which a visible Chrome launch
  uses when no `--profile` and no `--temp` is given and no Directory Rule
  matches. The name is a constant.
  A headless launch, a Camoufox launch and a `--temp` launch without
  `--profile` get a throwaway session instead. The default is applied at the
  CLI boundary (`profiles.resolve_launch_profile`); `lifecycle.launch` with
  no profile still means a throwaway session.
- **Directory Rule** - an entry of the `profiles_by_directory` setting: a
  pattern on the name of the directory a launch runs in, mapped to a Named
  Profile. The first matching rule, in file order, takes the Main Profile's
  place, and only there: `--profile`, `--temp`, a headless launch and a
  Camoufox launch never read the rules. The launch document reports the
  rule as `profile_rule`. A malformed rule is a usage error (exit 2) for
  every launch that reads the rules (`profiles.directory_rule`).
- **Profile Reuse** - a launch into a profile held by a live Chrome
  instance of the same mode (headed or headless) returns that instance and
  opens a new window in it, instead of failing. It prints the holder's
  launch document with `"reused": true` and the new page's `"target"`, and
  makes the holder a Shared Instance. Launch options a running browser
  cannot take refuse it; a holder that is closing is waited for up to 20
  seconds. The rules live in `profile_reuse`, at the CLI boundary;
  `lifecycle.launch` still refuses a held profile.
- **Shared Instance** - an instance that Profile Reuse has reused, recorded
  as `"shared": true` on its registry entry and in `status`. It stays shared
  until it is retired. With more than one page, a page verb that names no
  page (`--target` or `--url`) refuses rather than guess, and `stop` needs
  `--target` or `--all`. With exactly one page, such a verb drives the page
  it checked, by its full target ID, so a page opened after the check is
  never taken instead.
- **External Endpoint** - a browser this tool did not launch, driven per
  invocation and absent from the registry. Reached three ways: `--endpoint`
  with an HTTP DevTools address, `--endpoint` with a raw
  `ws://HOST:PORT/devtools/browser/ID`, or `--chrome-profile DIR`, which reads
  the `DevToolsActivePort` file in the user-data-dir Chrome was started on.
  Loopback only. The absence of a registry entry is the safety property: the
  directory behind it is the person's, not one this tool made, and the
  registry is what `stop` and `cleanup` act on. `Browser.close` and
  `Browser.crash` are refused over an endpoint; everything else passes.
  Measured on Chrome 153, the browser refuses remote debugging on its own
  default data directory, so an External Endpoint is always a Chrome started
  for debugging on a profile of its own, never the everyday browser.
- **Lease** - the registry record that makes one managed instance
  expirable: its state (`auto`, `closing`, `retained`, `close_failed`), an
  optional owner, its keeper, its idle timeout, its last-activity stamp, and
  the running commands protecting it, and once a close is claimed its
  `close_reason` (`owner`, `idle` or `windowless`). Every managed launch gets
  one, owner or not. A lease written before idle expiry existed parses as an owner-only
  lease with no idle timeout, so it is never expired by a keeper that did
  not know about it.
- **Keeper** - the detached per-instance process that watches one lease and
  closes that instance's browser when the lease says so: the owner exited,
  the idle timeout passed, or Windowless Close is due. It also watches a
  retained Chrome instance, for Windowless Close only; a retained Camoufox
  instance has no close condition left, so its keeper exits and `status`
  reports its keeper as `"none"`. It is the only thing
  enforcing the timeout, so a keeper that dies leaves the instance
  unexpired until a new one starts; a missing keeper is visible in `status`
  (`"attention"`). `bt cleanup`, and `bt launch` after its own work, restart
  the keeper of a live Chrome instance in lease state `auto` or `retained`
  whose keeper is gone (#273). There is no global watchdog and no service.
- **Windowless Close** - the keeper closes an instance that has shown a page
  and then had no page target for 10 seconds. A restarted keeper is armed
  from its first read, since its browser is past its first window. It reads
  the instance's loopback `/json/list` every second; a read that fails
  counts for nothing, and the read is not Activity. A count read before a
  registry lock wait longer than that interval closes nothing: the next
  read decides. It applies to Chrome instances,
  headed or headless, in lease states `auto` and `retained`, and a running
  command protects an `auto` instance from it.
- **Idle Timeout** - how long a managed instance may sit without activity
  before its keeper closes it. The default is one hour, set per instance at
  launch (`--idle-timeout`) or changed on a running instance (`bt configure`).
  The deadline is wall-clock time, so an instance that slept through it
  closes on wake rather than receiving a fresh hour. `bt retain` exempts an
  instance from it.
- **Activity** - a browser-tools command that resolved a registered instance
  and drove it. Activity is the lifetime of that command: it protects the
  instance while it runs, and the countdown restarts when it finishes,
  including when it failed. Overlapping commands each hold their own
  protection. Registry inspection, another instance, a command that failed
  before it resolved the instance, page-generated traffic and use of the
  browser outside this tool are not activity.
- **Interstitial** - an anti-bot challenge page (Cloudflare, DataDome,
  Akamai, PerimeterX, Imperva, AWS WAF). Detected by multi-signal
  heuristics after navigation; some types auto-retry.
- **Curated Verb** - a `bt` subcommand that owns a CDP interaction the caller
  would otherwise assemble by hand. A gap becomes one when its raw CDP form
  needs JavaScript or prose quoted inside JSON inside a shell line, or when
  the obvious thing takes more than one CDP call. Otherwise it is a recipe in
  The Manual, not a verb.
- **Bounded Capture** - the family of `screencast`, `trace` and `heap`:
  one invocation starts, drives or waits, collects, writes and exits. Nothing
  outlives it. Screencast ends at its duration or frame cap; trace ends at its
  duration or Step Run bound; heap completes when its snapshot arrives.
  A trace wraps the existing Step Run and cannot itself be a step. A heap
  snapshot completes within its own step.
- **Capture Verb** - a Curated Verb that is a Bounded Capture: `screencast`,
  `trace` and `heap`.
- **Analysis Verb** - a Curated Verb that reads a file a Capture Verb wrote
  and computes over it, touching no browser except to read its version.
  `insights` is the only one, and it takes no instance argument for that
  reason.
- **Payload Reachability** - the rule that decides whether a capability can be
  a recipe at all. A capability whose result arrives as CDP events, or as a
  stream handle a later call must redeem, cannot be expressed through raw
  passthrough or through a Step List: passthrough returns one command's return
  value and collects no events, and no step reads another step's output. Such
  a capability is a Curated Verb or it does not exist. Tracing, heap snapshots
  and response bodies all fall under it, which is why `trace`, `heap` and
  `network-get` are verbs rather than documented CDP calls.
- **Dialog Policy** - the answer `bt` gives to every JavaScript dialog raised
  during an invocation, fixed before the invocation starts. `--dialog dismiss`
  is the default and actively declines; `--dialog accept[:TEXT]` confirms. The
  invocation owns it, so a step cannot override the run's. Every answered
  dialog is recorded under `dialogs` in that invocation's own document, which
  is what distinguishes a policy that fired from one that never had to.
- **Step Run** - the whole of `run`: one invocation, one CDP connection, one
  attached session, many steps. It is the only place a browser-driving verb
  runs over a session it did not open. Nothing outlives the invocation, so it
  holds the same property Bounded Capture does and is not a session daemon.
  Network is enabled before step one. The runtime holds a **Response Buffer**
  per attached session: response metadata and completion state retained for
  the run, so `network-get` can read traffic an earlier step caused. Bodies
  remain in Chrome and are subject to its retention limits.
  The run resolves the instance, the endpoint and the page once, before step
  one; a step may name none of them. It stops at the first failing step and
  rolls nothing back, because a step that has run has already reached the
  browser. `--timeout` bounds the whole run and defaults to no deadline,
  since every step already bounds itself.
- **Step List** - what a Step Run runs: an ordered list of verb phrases, one
  per line, read from a file or stdin. It is data, not code. There are no
  variables, no conditions, no loops, and no way for one step to use another
  step's output, so reading an untrusted Step List is no more dangerous than
  accepting untrusted `bt` arguments. Lines are split the way a shell splits
  them. A line whose first non-blank character is `#` is a comment; `#`
  anywhere else is an ordinary character, so a URL fragment or a `--text`
  value carrying one does not need quoting for that reason. The whole list is
  validated against the same parser and the same preconditions a bare
  invocation uses, before step one runs, so a malformed list is exit 2 with
  nothing sent.
- **Run Document** - the single JSON document a Step Run prints, on success
  and on failure alike: a `run` object carrying the step count, how many
  completed, and the status, and a `steps` array with one entry per step
  *attempted*. A step's `result` is what that step prints alone, unchanged,
  which is what lets a caller parse a run with what it already has. Steps
  never reached are absent. The caller contract is ordered, and The Manual
  says so: read the exit code first, then `run.status`, then the steps.
- **UID** - the handle a snapshot gives a node, used by `click` and `fill`
  to address it: `<docToken>-<backendNodeId>`. Valid for the lifetime of the
  document that produced it.
- **Document Token** - the `docToken` half of a UID: the frame id and the
  full `loaderId`, hashed to 12 hex characters. Both halves are needed. The
  loaderId changes on every navigation, which makes the token the staleness
  guard. The frame id is what lets one snapshot hold several documents,
  because a `backendDOMNodeId` is unique within a renderer process, not
  within a browser - measured, a cross-origin child's ids overlapped the
  page's on 5 of its 7 nodes. A UID is checked against every document live
  in the page, not against the main frame's alone.
- **CPU Profile** - what the `cpu-profile` verb records: the page's JavaScript
  through `Profiler.*` on the invocation's attached session, for a fixed
  window or, with `--watch`, after the main thread becomes busy. It has the
  shape of a Bounded Capture and prints its report instead of writing a file.
  It is one verb because a profile is an enable-start-stop sequence and
  domain enable state belongs to one session, which a `bt` invocation does not
  outlive. The implementation module is `cpu_profile`.

- **Out-of-Process Frame** - a cross-origin iframe that Chrome's site
  isolation runs in its own renderer process, giving it its own CDP
  `iframe` target. It is absent from `Page.getFrameTree` on the page
  session and its lifecycle events do not arrive there, so nothing reaches
  it without attaching to that target. `--frames all` does; the default
  `--frames page` does not, and `frames list --frames all` marks one
  `[out-of-process]`.

- **Frame Session** - the CDP session attached to one Out-of-Process
  Frame's target, below the page session and owned by `frame_sessions`.
  It enables `Page` and `Runtime` on that target and reads its frame tree,
  which is what puts the frame in the listing. A frame the map holds names
  the Frame Session answering for it, or none, which means the page
  session. Bounded at 32 sessions and 10 levels of nesting; a frame past
  either bound is listed `[unreachable]`, never dropped in silence.

  It is the session a frame-scoped read goes to. The execution-context
  map is keyed by `(frame session, context id)`, because a context id is
  unique within one renderer and means nothing outside it, and a destroy
  or a clear is scoped to the session it arrived on. `storage get` on a
  selected Out-of-Process Frame reads that frame's own storage, at any
  nesting depth.

  It is also the session a UID-addressed command goes to. With
  `--frames all`, `snapshot` reads each frame's accessibility tree on the
  session that owns it and splices the child under the `Iframe` node its
  `DOM.getFrameOwner` names, so nodes inside a cross-origin iframe get
  UIDs and `click` and `fill` reach them.

- **Spliced Frame Tree** - the single tree `frames list` prints, built by
  attaching each Frame Session's own frame tree under the parent frame its
  root names in `parentId`. The attachment point is given by Chrome rather
  than guessed. A child whose parent is not in the map yet is held, not
  hung somewhere else, and spliced when the parent arrives. The invariant
  is the one the page tree already had: a frame the map holds is reachable
  from the root, exactly once, and a selection resolves in the order
  `frames list` prints.

- **The Manual** - `bt guide`, the complete `bt` surface and the only
  documentation an agent reads before driving a browser. It lives in
  `src/browser_tools/GUIDE.txt` and ships as package data.
  `tests/test_guide.py` enumerates the verbs from the parser and fails the
  build when one has no entry, and reads `[project.scripts]` so a console
  script with no manual entry fails the build too. The manual covers the CPU
  Profiler in its own section for that reason.

- **Insight Set** - the trace engine's group of performance insight models for
  one navigation and its time bounds, URL and frame. The engine may also group
  meaningful work before a navigation under its `NO_NAVIGATION` key. An Insight
  Set carries successful models separately from `modelErrors`. It is not a
  synonym for a whole trace or an interaction. The measured duration and
  click-only captures on an already loaded page produce zero sets; include a
  navigation in `trace --steps` when capturing for `insights`.

## Module names (architecture)

- **CDPRuntime** - the deep half of the CDP layer: owns the background
  thread, event loop, WebSocket connection, frame manager, and screencast
  recorder. Each CLI invocation builds one, uses it, and tears it down;
  nothing keeps it alive between calls. One invocation is one runtime, not
  one verb: a Step Run's steps all share the runtime the run opened, which
  is why a `frames select` step governs the steps after it. It also carries
  the run's deadline, so `--timeout` reaches a wait a step is already
  sitting in rather than only the gaps between steps. `CDPHandler` is the composition
  root and 18-tool handler registry above it, reaching the browser through
  the runtime's `client` / `frame_manager` / `screencast` seam instead of
  owning connection state. Both classes live in `cdp_handler`.
- **Interstitial Detection** - owns the post-navigation challenge-response
  policy end to end: detection-script loading, two-pass single-shot detect,
  auto-retry for JS-solvable challenges, dedupe, and formatting. The retry
  tuning (delay, max retries, retryable types) lives in the module next to
  the retry loop that reads it. `CDPHandler` exposes only a thread-safe
  `run_post_navigation_detection` that marshals onto its event loop; it owns
  no detection policy. The implementation module is `interstitial`.
- **One-Shot Session** - the connect/resolve-target/attach/detach protocol
  for a single CLI invocation: open the browser-level CDP connection, list
  and sort page targets, resolve one, attach an isolated `Target` session,
  yield it to the caller, and always detach afterward, best-effort. One seam
  shared by `passthrough` (raw `Domain.method` dispatch), `events` (`wait`),
  `list_verbs` (`console-list`/`network-list`), and `curated` (`screenshot`)
  instead of four byte-identical copies. A matching `cli_cdp_errors`
  decorator maps the seam's own failures (ambiguous/not-found target, no
  page, CDP, connection, unknown instance) to `LifecycleError`; each verb's
  own errors (`UsageError`, `WaitTimeout`) pass through untouched. Inside a
  Step Run the seam is not entered per verb: the run attaches once and every
  step runs over `(client, sessionId)`, so the same verb body serves both
  shapes. `domains_enabled` lives here for that reason - a step gives back
  every domain it turned on, except `Page`, `Runtime` and `Network`, which belong to the
  run. The implementation module is `one_shot`.
- **Lifecycle** - the layer that owns profiles, the profile root, engine
  routing, and the registry call sites the verbatim vendored modules cannot
  carry. `launch`, `status`, `stop`, `cleanup` and `retire_instance` live
  here. A defect inside a verbatim vendored module is corrected here, at the
  call site, never in place. The implementation module is `lifecycle`.
