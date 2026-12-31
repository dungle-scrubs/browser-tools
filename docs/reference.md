# Browser Tools reference

This page covers command groups, configuration, browser lifetime, and the internal layout. Run `bt guide` for every command's syntax, output, and refusals. The manual ships with the installed version; `bt --version` identifies that version.

## Commands

`bt` and `browser-tools` are aliases. Browser-driving commands accept a leading instance name, for example `bt web-01 snapshot`.

| Task | Commands |
| --- | --- |
| Manage browsers | `launch`, `status`, `stop`, `retain`, `configure`, `cleanup` |
| Manage saved logins | `profile list`, `profile delete NAME`, `profile migrate` |
| Sign in to a pre-approved 1Password account | `login` |
| Open a sign-in link read from a private pipe | `open-link` |
| Show what a sign-in is waiting for, on the page | `progress` |
| Read help | `guide`, `help`, `--help`, `--version` |
| Configure window marking | `window-border` |
| Read and interact with pages | `snapshot`, `click`, `fill`, `navigate`, `eval`, `press`, `hover`, `type` |
| Wait for page state | `wait-text`, `wait-idle`, `wait-stable`, `wait` |
| Inspect traffic and console output | `console-list`, `network-list`, `network-get`, `attach` |
| Inspect frames and storage | `frames list`, `frames select`, `frames reset`, `storage get` |
| Check challenge pages | `detect` |
| Capture pages and performance | `screenshot`, `screencast`, `trace`, `heap`, `insights`, `cpu-profile` |
| Run several steps in one connection | `run` |
| Send Chrome DevTools Protocol directly | `Domain.method '{"key":"value"}'` |

`cpu-profile` reports the JavaScript functions with the most self time. It records for `--duration` seconds, or with `--watch` waits for the main thread to become busy and records from there. `--format text` prints a table; the default is one JSON document.

## Launch and browser lifetime

Chrome is the only engine. Without a channel or binary override, the launcher looks for regular Google Chrome stable, then Chromium where available. `--channel stable`, `--channel beta`, `--channel dev`, and `--channel canary` select an installed channel. Canary is not the default.

`BROWSER_TOOLS_CHROME_BINARY` overrides auto-detection and an explicit `--channel`. The value must be an executable file. Chrome for Testing or a headless-shell binary can be used for isolated tests.

| Launch option | Effect |
| --- | --- |
| `--headless` | Run without a visible window. The default is headed. |
| `--name NAME` | Choose the instance's base name, independent of the current directory. |
| `--profile NAME` | Reuse a persistent browser profile and its login state. A visible Chrome launch without it uses the profile `main`, or the profile a [`profiles_by_directory` rule](#settings) maps the current directory to. When a live instance of the same mode already holds the profile, the launch opens a new page in it and prints `"reused": true` and the page's `"target"`. |
| `--temp` | Start a throwaway session that is deleted on stop, instead of the main profile. |
| `--1password` | With a named profile (`--profile`, or `main` on a visible launch) on macOS, provision the signed installed 1Password desktop helper for the official stable extension. Fresh macOS Chrome sessions, named or temporary, get the registration and the pin default automatically when the official source exists. See `bt guide` for policy and limits. |
| `--owner PID` | Close the browser when that process exits. |
| `--idle-timeout DURATION` | Close the browser after this long without activity. The default is `1h`. |
| `--port PORT` | Use an explicit debugging port instead of auto-allocation from 9422 upward. |
| `--fingerprint FILE` | Pass a fingerprint profile's launch flags. This file is not a saved login. |
| `--workspace NAME` | Override the OmniWM workspace for this visible launch. `NAME` is a raw name (`34`) or a display name (`X`). |
| `--new-window` | Request a separate window when reusing a profile. |
| `--no-window-border` | Disable the border, badge, and tab-title marking for this launch. |
| `--background-throttling` | Let Chrome pause rendering and timers in a covered or hidden window. Without it, a headed launch starts Chrome with `--disable-backgrounding-occluded-windows`, `--disable-renderer-backgrounding` and `--disable-background-timer-throttling`, so a page keeps loading and accepts input while its window is behind others. A headless launch gets none of the three. |
| `-- BROWSER_ARGS` | Pass remaining arguments to the browser. |

Fresh macOS Chrome sessions, meaning a brand-new named profile or a temporary unnamed launch, are registered with the installed official 1Password native host automatically, and the preference document created for them pins the official stable 1Password extension (`extensions.pinned_extensions`). Chromium retains pinned IDs it does not recognize yet, so the pin takes effect when the extension is later installed (the `kPinnedExtensions` preference in [`extensions/browser/pref_names.h`](https://source.chromium.org/chromium/chromium/src/+/refs/tags/157.0.8103.39:extensions/browser/pref_names.h) and the stale-ID retention in [`chrome/browser/ui/toolbar/toolbar_actions_model.cc`](https://source.chromium.org/chromium/chromium/src/+/refs/tags/157.0.8103.39:chrome/browser/ui/toolbar/toolbar_actions_model.cc), tag 157.0.8103.39). Existing profiles are only provisioned with `--1password`. The pin seed never reads or rewrites an existing preference document or pin choice, and a pinned extension can be unpinned in the toolbar like any other. The password-manager preference updates that every launch already performs still apply to existing documents. A present but invalid official source fails that session's first launch before any browser starts. The launcher then cleans up the failed temporary session's directory; a nonempty Named profile directory is kept for an explicit `--1password` retry, and a directory whose cleanup itself fails is retained with its path logged and never reused. Relaunching retries.

An instance name is the base name plus the first free two-digit suffix. A launch from a directory called `web` starts with `web-01`; `--name demo` starts with `demo-01`. Names are lowercased. Read the actual name from launch output rather than assuming a suffix.

A plain launch runs until stopped or until it goes idle. Every managed launch gets a lease and its own detached keeper. The keeper closes the browser after `--idle-timeout` (one hour by default) with no activity on that instance, and with `--owner PID` it also closes the browser when the owner exits, including after SIGKILL. An instance that has shown a page and then had no page for 10 seconds is closed too (Windowless Close), so closing an agent's last window, or Quit from the Dock, ends it. Choose an owner process that spans the task, not a temporary command shell. Task completion still needs `bt stop` if the owner remains alive.

Activity is a browser-tools command on that instance: navigation, snapshot, screenshot, click, evaluation, raw CDP, a login, an attach, a wait. A running command protects the instance while it runs, and the countdown restarts when it finishes, including when it failed. Help, status, registry inspection, another instance, and traffic the page generates on its own are not activity, and neither is using the browser by hand. Overlapping commands each hold their own protection. Reusing a profile restarts the countdown. A retained browser reports a null deadline. Both `retain` and `configure` require a live browser. The `cleanup` command covers the whole registry and rejects an instance prefix.

A duration is one or more number-and-unit groups (`90s`, `30m`, `2h`, `1h30m`, `1d`), the units `s`, `m`, `h` and `d`, largest unit first, each at most once, at most seven days in all. A bare number is refused.

`bt configure INSTANCE --idle-timeout DURATION` changes the timeout of a running managed instance and restarts its countdown. It refuses once the close has been claimed, so an extension is never reported as done while the browser is closing.

The deadline is wall-clock time: an instance that slept through its deadline closes when the machine wakes. The keeper is the only thing enforcing the timeout, so a keeper that dies leaves the instance unexpired until a new one starts. `status` reports a missing keeper, and a live instance whose lease is `auto` or `retained` and whose keeper is observed gone also carries `"attention"` on its row, naming the fix: `bt cleanup` restarts its keeper. `status` itself changes nothing. `bt cleanup` starts a new keeper for each such instance, and every `bt launch` does the same after its own launch or reuse has succeeded, without letting a failure change the launch's output or exit code. The check and the record of the new keeper happen under the registry lock, so two commands never start two keepers, and a keeper whose process cannot be read is left alone. A restarted keeper does not wait for a first page: a browser with no page closes 10 seconds after the restart.

`bt retain INSTANCE` cancels automatic owner-exit cleanup and the idle timeout for a handoff; Windowless Close still applies, so a retained instance closes once its last window is closed. Retain has no maximum age: a retained browser that still has a page is in use, and `bt stop` ends it. It does not turn a headless browser into a visible one. A browser whose automatic close has started cannot be retained. `status` reports lease state, the idle deadline, the active operations and cleanup failures; `stop` is the recovery command.

`stop` closes the browser and removes its registry entry. Persistent profiles remain. An instance a second launch reused is shared: `stop` then needs `--target ID` to close one page or `--all` to stop the whole browser, and a page command with several pages open needs `--target` or `--url`. `cleanup` removes stale entries and orphaned session directories, never live instances or saved profiles, then restarts any missing keeper as above. It prints `removed`, `keepers_restarted` and `keepers_failed` (instance name to error); a keeper that fails to start leaves its browser running and does not change the exit code. `profile delete NAME` deletes the profile's login state and refuses a profile held by a live instance.

## Profiles and configuration

A named profile is a browser user-data directory. One live instance can hold it at a time. A second launch into a held profile reuses that browser in a new page when the holder is in the same mode (headed or headless); it ignores browser flags after `--`, takes at most one URL there, and refuses `--port`, `--channel`, `--fingerprint`, `--owner`, `--idle-timeout`, `--1password`, `--no-window-border` and `--background-throttling`, because launch options cannot change a running browser. A holder in the other mode fails the launch. A visible Chrome launch without `--profile` uses the named profile `main`, so its logins survive restarts; a [`profiles_by_directory` rule](#settings) can replace `main` with a profile chosen from the directory name. On macOS, open a profile with saved logins from the Mac's own desktop session: a Chrome started from an SSH login cannot reach the login keychain, deletes the logins it cannot decrypt and saves no new ones, so bt refuses that launch for a profile that holds cookies. A `--headless` launch without `--profile` and any launch with `--temp` use a fresh temporary directory that starts logged out and is deleted on stop.

| Variable | Meaning and default |
| --- | --- |
| `BROWSER_TOOLS_PROFILES_DIR` | Persistent profile root. Takes precedence over `XDG_DATA_HOME`. |
| `XDG_DATA_HOME` | Profiles live under `browser-tools/profiles`; otherwise they use `~/.local/share/browser-tools/profiles`. |
| `BROWSER_TOOLS_REGISTRY` | Override the registry file, normally under `/tmp/chrome-agent/`. |
| `BROWSER_TOOLS_CHROME_BINARY` | Override the Chrome executable, including when `--channel` is present. |
| `BROWSER_TOOLS_LEGACY_PROFILES_DIR` | Override the old profile root, normally `/tmp/browser-tools-profiles`. |
| `BROWSER_TOOLS_ALLOW_NO_KEYCHAIN` | `1` opens a profile with saved logins outside the macOS desktop session (an SSH login, for example), where Chrome deletes them. Unset, that launch exits 1. |
| `XDG_CONFIG_HOME` | Settings live in `browser-tools/settings.json`, the approved-login policy in `browser-tools/logins.json`, and a project-specific interstitial detection override in `browser-tools/detect-interstitial.js`; otherwise they use `~/.config/browser-tools/`. |

Profiles left under the old temporary root appear with `"legacy": true` in `profile list`. `profile migrate --dry-run` previews migration to durable storage. `profile migrate` moves them, and `profile migrate --back` moves them back. Launching one legacy profile migrates that profile automatically. A live holder or a destination name collision prevents migration.

### Settings

The settings file, `settings.json`, contains one JSON object:

```json
{
  "window_border": "on",
  "background_tabs": true,
  "workspace": "X",
  "profiles_by_directory": {
    "progression-*": "progression",
    "reviewsion-*": "reviewsion"
  }
}
```

Both `background_tabs` and `workspace` are optional. By default a reused launch opens a window and leaves placement to the window manager. With the settings above, visible launches use the OmniWM workspace displayed as X (raw name 34) and reuse a profile in a background tab when all its windows are there. Check `workspace_error` if placement fails. An unknown or ambiguous workspace name is a usage error (exit 2), and an OmniWM that does not answer fails the launch before Chrome starts (exit 1). Commands emulate focus on hidden managed pages while attached, which changes the visibility and focus a page observes. External endpoints are unaffected.

`bt window-border off` changes the persistent `window_border` setting for running and future marked windows. The tab-title prefix stays. `bt window-border on` restores the border.

`profiles_by_directory` chooses the profile of a visible Chrome launch that has neither `--profile` nor `--temp`, from the name of the directory the launch runs in. Edit the file to set it; no command writes it. Each key is a pattern matched against the directory's own name, not its path: `*` matches any run of characters, `?` one character, `[abc]` one of a set, and letter case counts. The first matching rule in file order wins, and a directory no rule matches opens `main`. With the rules above, `bt launch` in a directory named `progression-web` opens the profile `progression` and prints the rule that chose it:

```json
"profile_rule": {"pattern": "progression-*", "directory": "progression-web", "profile": "progression"}
```

`--profile NAME` and `--temp` override every rule, and a `--headless` launch without `--profile` still gets a throwaway session. A malformed rule, or one that maps to a name `--profile` would refuse, exits 2 with the file and the entry on every launch that reads the rules, whichever directory it runs in. So does a settings file that is not a JSON object or that repeats a key, and a `profiles_by_directory` that is `null` or anything else but an object: only a missing setting or an empty object means no rules.

## Page selection and state

With one registered instance, the instance name can be omitted. With several, specify it before the command. Page selectors are separate:

- `--target SPEC` selects a 1-based index in target-ID order, or a target-ID prefix.
- `--url SUBSTRING` selects a page by URL. It is mutually exclusive with `--target`.
- Without a selector, a page command drives the only page. When several pages are open, it exits 1 and lists them. No command picks a page for you.

A snapshot UID has the form `<docToken>-<backendNodeId>`. It remains valid until navigation. A new snapshot does not invalidate earlier UIDs from that document. Nodes without a backing DOM element are readable but cannot be clicked or filled.

Every standalone command opens a new CDP session and detaches when it finishes. Cookies and the loaded page remain in the browser. Selected frames, enabled protocol domains, DOM `nodeId` values, and most emulation overrides do not carry between commands. Put dependent steps in one `bt run` invocation. The guide's WHAT DOES NOT CARRY BETWEEN INVOCATIONS section lists the exceptions and examples.

A Step List has one verb phrase per line, without `bt` or an instance name. Blank lines and full-line comments are ignored. There are no variables, loops, conditions, or substitutions from earlier output. A run validates the list before step 1, stops at the first failure, and does not undo completed steps.

Frame inspection defaults to same-process frames. `--frames all` also reaches cross-origin iframes for commands that support it. In a run, frame selection persists across steps. `storage get --frame PATTERN` selects a frame by URL pattern for that read.

`navigate` returns when the navigation commits, before the page finishes loading. `--wait idle` or `--wait stable` then waits on the same connection, as `wait-idle` and `wait-stable` do with their default bounds, and a failed wait exits 1 with a message that says the navigation was sent. With `--wait idle` or in a run, the quiet window starts when observed requests finish or fail. WebSocket and EventSource connections are excluded. Standalone `wait-idle` samples resource timing entries and can miss an unfinished fetch. Use `wait-text` to check for a visible result. `navigate` is also a step in a Step List, where it takes no `--dialog`.

The driving commands that support `--dialog` actively dismiss JavaScript dialogs by default. `--dialog accept` accepts them; `--dialog accept:TEXT` supplies prompt text. Answered dialogs appear under `dialogs` in the output. The policy applies during that invocation, not to future commands.

## External browsers

`--endpoint` and `--chrome-profile` drive a Chrome started for debugging on a data directory of its own. Chrome refuses remote debugging on its default data directory, so the everyday Chrome profile is not attachable through this path. On macOS, the launch shape is:

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --user-data-dir="$HOME/.local/share/bt-debug-profile" \
  --remote-debugging-port=0
```

After that browser starts:

```bash
bt snapshot --chrome-profile "$HOME/.local/share/bt-debug-profile"
```

`--chrome-profile DIR` reads `DevToolsActivePort` from that user-data directory and verifies which loopback peer matches it. `--endpoint` accepts an HTTP debugging endpoint or a browser WebSocket URL. For example, `bt snapshot --endpoint ws://127.0.0.1:PORT/devtools/browser/ID` uses the endpoint from your browser. Only literal `127.0.0.1` and `::1` hosts are accepted, not `localhost` or remote addresses.

Use only a browser you started for the task. Port 9222 is Chrome's debugging default and may belong to someone else's browser. A CDP endpoint grants unauthenticated control of that browser, including its cookies.

External connections write nothing to the registry. `status` does not list them, and `stop`, `retain`, and `cleanup` cannot manage them. `Browser.close` and `Browser.crash` are refused over an external endpoint. These refusals do not make the remaining CDP commands read-only.

The guide's EXTERNAL BROWSERS section covers discovery, policy refusals, SSH forwarding, and connection deadlines. Measurements on Chrome 153 found no Allow prompt when Chrome was started with its own debugging profile. A timeout alone does not establish whether Chrome wants approval, is hung, or is not the process listening on that port.

## Captures and optional dependencies

The default Python install depends only on `websockets`. The optional extra is `profiling`, for Pillow-assisted blank-screenshot detection; `all` installs it too. The `profiling` extra is not required for the CPU profiler command.

Trace and heap captures replace the destination only after a successful capture. A failed step can still produce a complete trace. The nested Run Document includes the same dialog records as a plain run.

`trace` writes Chrome trace JSON for the Performance panel. `heap` writes a `.heapsnapshot` for the Memory panel. `screencast`, `trace`, and `heap` start and finish within one invocation. There are no separate start and stop commands. A trace needs `--duration`, `--steps`, or both. To capture a navigation or interaction, put that action inside the trace's Step List. A trace of an already-loaded idle page may have no navigation to analyze.

`bt insights --setup` installs the pinned trace engine into the installed Python package. It needs Node.js 22+, npm, network access to the npm registry, and write access to that package. It runs `npm ci --omit=dev --ignore-scripts` using the committed lockfile. No other command installs this runtime automatically. Analysis without setup exits 2.

`insights` reads a trace back as English without a running browser. Its pinned trace engine has provisional validation for Chrome 151.0.7922.34 and 153.0.0.0 only. Other or missing browser versions fail validation unless `--ignore-engine-mismatch` is explicit. This is a compatibility limit, not a claim that every Chrome build between those versions works.

Trace analysis does not produce Lighthouse scores. Lighthouse can connect to a headless Browser Tools instance by its actual debugging port; the guide includes the recipe and its browser-state effects.

## Output and exit codes

Most commands print a JSON document to stdout. `guide` and `help` print plain text, `attach` streams JSON Lines, and `insights` and `cpu-profile` support `--format text` on success. CLI `--help` and `--version` are also plain text. Diagnostics go to stderr.

| Code | Meaning |
| --- | --- |
| `0` | Success. |
| `1` | Operational failure, such as a closed browser, deadline, held profile, or stale UID. |
| `2` | Invalid or refused usage. |

Do not parse stdout as proof of success. A failed Step Run prints a partial Run Document. A trace can still be written when its step run fails, and insights diagnostics or partial results can also be JSON. Check the exit code before reading results.

## Architecture

The CLI is the only interface. It exposes no MCP server or broker. Each browser-driving invocation opens its own connection. Chrome exposes the debugging endpoint; window supervisors and owner-exit keepers can outlive a command.

Each upper layer consumes the layer below it. Curated tools use the same CDP send path as raw passthrough, so a browser-supported protocol method does not need a dedicated verb.

| Layer | Name | Contents |
| --- | --- | --- |
| 4 | Front | CLI commands, `bt guide`, and the agent skill that points at it |
| 3 | Policy | Named profiles, profile roots, and fingerprints |
| 2 | Native toolset | Curated CDP consumers, profiling, and window marking |
| 1 | Core | Registry, liveness, launcher, supervisor, attach, passthrough, and live-schema help |
| 0 | Browser | Chrome or Chromium over CDP |

Source files are under `src/browser_tools/`:

```text
cli.py                     Argument parsing, dispatch, exit codes
  lease_cli.py             The lease feature's arguments and dispatch
  launch_window.py         Launch window options: marking, rendering while covered
  cli_verbs.py             Curated-verb parsers and shared parser flags
  profiles.py              Which profile a launch uses; profile list and delete
  profile_reuse.py         Profile Reuse and Shared Instance rules: launch, page and stop refusals
  verb_args.py             The instance and value a free-form verb names
lifecycle.py               Launch, status, stop, cleanup, profiles
  onepassword.py           Opt-in signed desktop-helper registration
  process_utils.py         Process and port utilities
  supervisor_process.py    Whether a recorded process is still ours
  supervisor_entry.py      The supervisor's process entry: wires retirement
                           and the border setting into the core
  stop_budget.py           The waits one stop makes, under the registry lock wait
  task_lease.py            Lease, keeper and activity: owner exit, idle expiry, retain
  keeper_process.py        Starting one keeper: spawn, ready, identity
  keeper_restart.py        Restarting a missing keeper; the status attention field
  windowless.py            Windowless Close: the keeper's page-count watch
  identity.py              Process identity: PID plus start token, observed
  idle.py                  Idle timeout durations and deadlines
endpoint.py                External endpoint checks and refusals
  chrome_discovery.py      DevToolsActivePort discovery
  external_connection.py   Bounded external connections
  devtools_http.py         HTTP reads to validated addresses
passthrough.py             Raw CDP and focus guard
curated.py                 Curated commands over a short-lived handler
  curated_defaults.py      Defaults the curated verbs and their parsers share
  curated_checks.py        Argument checks a verb and Step List validation share
  curated_runtime.py       eval, press, hover, type, wait-text, network-get
  dialog_policy.py         Per-invocation dialog answers
captures.py                Trace and heap captures
insights.py                Analysis setup and offline trace analysis
step_run.py                One connection for a list of steps
  step_list.py             Step List parsing and validation
one_shot.py                Connect, select page, attach, detach
  attached_session.py      Handler client over an attached session
login.py                   Approved 1Password logins: one configured form
  login_policy.py          The operator-edited policy file, validated first
  login_contract.py        Shared contracts: fixed diagnostics, reason
                          mapping, timeout rules, Deadline and Frame types
  login_form.js            Document-bound validation, fill, submit, clear
  login_guards.py          Dialog dismissal and suppression of CDP frame logs
  login_ownership.py       Positive ownership: recorded process identity,
                          the user-data directory it holds, and the
                          connected browser's own reported process id
  credential_relay.py      opchain --value-fd private relay recipe
open_link.py               Open a sign-in link read from a private pipe
progress.py                The progress verb: what a sign-in is waiting for
progress_store.py          The progress cards, one file per instance
events.py                  attach, wait, console-list, network-list
list_verbs.py              Frame and storage commands
usage.py                   Usage error type
manual.py                  The manual: whole, one section, or the section titles
user_settings.py           Persistent settings: window border, profile by directory
core/                      The core, from chrome-agent
  registry.py              Names, liveness, retirement
  launcher.py              Chrome launch
  desktop.py               Move a new window to the launching desktop (X11)
  supervisor.py            Window marking and retirement
  tab_marks.py             What the supervisor draws on one tab
  marker_scripts.py        The window marker's page scripts
  progress_card.py         The progress card's page scripts
  cdp_client.py            CDP WebSocket transport
  attach.py                Isolated event subscriptions
  protocol.py              Live protocol schema
  fingerprint.py           Launch-flag profiles
cdp_handler.py             CDP tool implementations
  cdp_calls.py             One CDP call from a tool, its errors, element reads
  native_snapshot.py       Accessibility tree and UIDs
  native_interaction.py    UID click and fill
  frame_manager.py         Frame tree
  frame_sessions.py        Out-of-process frame sessions
  interstitial.py          Challenge detection and retry policy
  screencast.py            Screencast capture
  screenshot_utils.py      Blank-frame detection
cpu_profile.py             JavaScript CPU profile capture and report
```

Origin and attribution are recorded in [NOTICE](../NOTICE). The [contributor guide](../CONTRIBUTING.md) covers module boundaries, and [CONTEXT.md](../CONTEXT.md) defines project terms. [Capability verification](capability-verification.md) records live checks. Design history lives in [RFCs](rfc/) and [ADRs](adr/).
