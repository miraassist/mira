# Working on Mira

Mira is a voice assistant for Home Assistant. This repository (miraassist/mira) holds the Home Assistant integration
(`custom_components/mira`) and the README people find first; the Mira service (Go), the HA app, the skills, the test
environment and the docs (specs, guide) are in [miraassist/mira-app](https://github.com/miraassist/mira-app), checked
out beside this one (`MIRA_APP` names another place). The rules below hold for both, and its `docs/spec/repositories.md`
says what lives where. Mira FRITZ!Box ([miraassist/mira-fritz](https://github.com/miraassist/mira-fritz)) follows the
same rules.

## How work goes

- **Plan, propose, go, build.** What you notice is a proposal with options; wait for a go. Build exactly what was
  asked. A question is answered, not acted on.
- **Every question with lettered options** (A, B, C), also yes/no; several decisions numbered (1, 2, 3).
- **No fallbacks or workarounds of your own**: an edge case or a problem is discussed first.
- **Replies to the maintainer in German**; everything in the repository in English (specs, code, comments,
  commits), except the user-facing texts and the guide, which come in German and English, and the skills, which stay
  German.
- **Try before building, test in code.** Before a flow waits for a signal (a state change, a call that returns when
  done, an event), make the exact call on the test HA and see the signal come in its state history: that trial is the
  only hand-made run, and its result goes into the spec's state table. After building, every check is code, at the one
  level that proves it: a unit test for what the code does; a coded e2e test (`testha compat`, a Go or pytest test
  against the test HA) for what only the real Home Assistant shows; an eval scenario (`evals/scenarios`) for what the
  model decides. What a unit test covers gets no e2e test on top. Nothing is played by hand in the session: no turns
  sent through the conversation API, no `techo5_fake.say`, no jobs started by hand, no scripts against the test HA.
  Debugging a failing test may look by hand; it then names what it looked at, and the fix comes with a test. The
  handover names the tests per level, the scenarios written, and what is left for the maintainer (what needs a voice
  or ears).
- **Test against the fake devices.** The fakes in the test HA (`testenv/techo5_fake`,
  [Fake devices](docs/spec/fake-devices.md)) are built for exactly these tests: use them while building. When a test
  needs something a fake cannot do, consider extending the fake (or ask) before building a detour or leaving it
  untested.
- **One flow at a time.** While a flow does not work, only it is built; whatever else comes up on the way goes into
  the private TODO list, unless it blocks the flow.
- **Evidence or "assumption".** A cause is named with its evidence (a log line, the state history, a pipeline run);
  without one it is called an assumption.
- **Terms**: the [Glossary](docs/glossary.md) is binding, in English and German, for the maintainer and for me: one
  word per thing, the counterpart in code and database named. A new term goes into the glossary before a spec uses
  it. In short: the Mira service, the HA app, the integration; a *turn* (one conversation as Home Assistant conducts
  it) and a *thread* ("Vorgang", a concern across turns). "The agent" means one of Mira's helpers, never the service.

## Specs first

- A feature starts as `docs/spec/<topic>.md` with its goal, the decisions (with date), what it does, and numbered
  **Steps**; its testable rules in `docs/spec/<topic>.feature`.
- **Existing building blocks first.** A new flow's spec first names the concept it hangs on (a thread with a plan, an
  announcement of a thread, a tool, a finisher) and gives the reason for every departure from it.
- **A flow that drives devices in sequence has a state table**: per transition the trigger, the signal, how Mira
  learns of it, and "checked on the test HA (date)"; with the ways to interrupt and to cancel. It is built only
  when every row is checked.
- **Every step of a spec says what happens when it fails, and who learns of it** (a log line, a repair, a sentence to
  the user, the caller's error): error paths are part of the spec, not only the green path. No error ends in nothing,
  an empty result or a quiet default the spec does not name.
- **Every error handler leaves a trace** ([Silent fallbacks](docs/spec/fallbacks.md), decision 4): a retry, an
  unexpected answer of a server, a request broken off, an error caught and carried on from writes a log line where
  it happens, with what failed, what it cost and what happens next. An error passed to a caller who logs it needs no
  line of its own. **An error names its input** (decision 5): the file, the URL, the text that did not parse (its
  start, also a model's answer); only secrets stay out.
- **A retry classifies the error first** ([Retries](docs/spec/retry.md)): only a retryable error (a lost
  connection, a timeout, a 429, a 5xx) is tried again; a fatal one (no channel, a refused token, a wrong request) ends
  at once with its trace. Every retry is bounded, its wait fits the error and the other side (exponential, linear or
  fixed; a wait the server names is kept) and overloads neither; the spec names the retryable and fatal errors, the
  bound, the wait and what happens on giving up. `internal/retry` is the building block.
- **Every tool and every step a voice turn waits for says what it does step by step and what it costs**: calls to
  Home Assistant or devices, downloads, subscriptions, waits, and what the turn waits for versus what runs after it.
  Anything that grows with the number of items is named.
- **A skill's spec has example dialogues**: one per kind of voice turn it handles (starting, the usual steps,
  asking back, an interruption, ending), each as the user's words and what happens. They come with the spec, before
  building.
- **The run on the test HA is an eval**: a skill's end-to-end run is written as eval scenarios (`evals/scenarios`),
  and what it finds or corrects is kept there. A simple skill has 3 or 4 scenarios.
- Every scenario has a fixed id (`AB-07`) that is never reused, and a tag `@stepN` for the step that builds it.
- A built step goes into the map in `docs/scenarios_test.go`; every scenario of it then needs a test named
  `TestAB07_…`.
- The spec's status line and its steps say what is built.

## Design rules

- **Do not rebuild what Home Assistant offers.** Its tools over MCP, its entities, events, actions and registries;
  media through Music Assistant.
- **Convention over configuration; few settings.** A setting for an edge case is not added. A setting lives in one
  place only; `mira.yaml` is the one truth, the pages write it.
- **The interface between the integration and the service**: new fields are optional both ways, so an older service
  and an older integration keep working. Check every change of it on both sides.
- **Push, not polling; filter at the source.** Watch what reports a change (state subscriptions filtered to the
  entities or domains needed, events, triggers); never fetch everything to filter it here, and never join two full
  lists here. Polling only where nothing reports a change, and the spec says why.
- **Signals, not timing.** A sequence (play, then speak, then listen) is coordinated by clear signals of state
  transitions: a state changes, an event comes, a turn arrives. Never by computed durations, estimated delays or
  sleeps. A time is only a safety net, or the very last resort where no signal exists, and then the spec says why.
- **What the code models, the model is told.** A new kind, state, field or thread that changes what a message, an
  entry or a tool result means is explained to the model in the same step: in the instruction, the prompt or the tool
  description that reads it. Modelling and explaining are specified and built together; a spec step that adds one
  names the other.
- **Handlers of a subscription never block**: they run on the connection's read loop and only pass the change on.
- **Whose a thread is follows clear rules** ([Threads](docs/spec/threads.md), Assignment): a thread is bound to a
  person or a room by its type; who speaks is decided by the voice alone.
- **User-facing texts** (pages, setup, options, repairs) are for Home Assistant users who are not technical: the next
  click, no terms they do not know.
- **Keep it understandable**: the simple variant; no elaborate safeguards where the worst case is a nuisance.
- **Public repository**: no facts of a real setup (addresses, host names, users, paths, secrets), only abstract
  recipes.

## Reviewing (and building)

A review reads the code for what a *second* party does at the same time, not only for style. Every question below is
asked of the code it covers, and each finding comes with evidence: best a test that forces the bad order or the odd
input and fails; else it is called an assumption. Findings are ranked by harm (a hang or a function lost for good, a
wrong action like a tool run twice, a lost result, a false error).

- **Lifecycle: what ends is cleaned up only when everyone using it is done.** For every `cancel()`, `Close()`,
  `delete`, dropped row or session: who else still holds it (a turn, a loop, a wait, a send on its way)? One party
  being finished never cuts or deletes what another still uses ([Endings](docs/spec/endings.md)).
- **Order.** For every flow with two channels (an answer and a push, a stream and a timeout, a turn and an agent's
  result, a start and a stop): what happens when the other one comes first? A test forces each order by a signal.
- **Concurrency.** For every shared state (a map of waits, a connection, a thread's row): what happens with two callers
  at once? Who alone writes it? The transport is separate from the logic over it, and one loop decides
  ([Remote agent calls](docs/spec/remote-agent-calls.md), [MCP connections](docs/spec/mcp-connections.md)).
- **Input from outside.** For every list or answer of Home Assistant, a server, a file: what happens when one entry
  has a type Mira does not expect? Not everything is read leniently; an entry is left out only where the rest still
  tells the truth; a parse error never crashes or hangs, always leaves a trace, and makes a repair when it keeps an
  important function from working ([Reading what comes in](docs/spec/parsing.md)). The test HA carries such entries on
  purpose.
- **Time.** Every read of the time and every wait goes through a clock; a bound of a call on the real time is marked
  `// real time:` with why; a test reads its own clock or a fixed date, and every part of a test that shares data
  shares its clock ([Tests](docs/spec/tests.md), rules 1 to 7; checked by `docs/clocks_test.go`).
- **Under load.** A test of an order or a race also runs repeated on two cores (`taskset -c 0,1 go test -count=20`),
  as GitHub's runners do; a race found there is a bug of the code until shown otherwise.

## Releasing

- **Semantic versioning**: a patch for fixes, a minor version for features and changed configuration. The service
  and the integration each have their own version and release apart; a live change raises the version of the side it
  changes. Each names the oldest version of the other it works with (`MinIntegration`, `MIN_SERVICE`), raised only
  when an older partner would fail, and such a release says so first in its notes.
- **The integration's release notes are what users see** (the Marketplace on update, the homepage's release line,
  which takes the first bold item under "New"): released together with the service, they bring the service's news
  first, for users; then the integration's own, only what a user notices. Internal things (actions updated, an
  interface for companions, what belongs to a paid companion) stay out.
- **The guide is updated before a release**: new pages, new skills, screenshots. Part of it is a **cross-check of
  the user-facing documents** against the code, the skills and the specs: the guide in both languages (against each
  other too), README, the HA app's DOCS.md, `mira.example.yaml`, the integration's texts, CONTRIBUTING and
  SECURITY; outdated or missing statements, menu paths and setting names, and the glossary's terms. Findings are
  listed first, then fixed.
- **`scripts/check.sh` before every push** (Go tests with the scenario check, pytest, hassfest); before a release
  `scripts/check.sh --release`, which runs every Go test again instead of taking it from the cache, and three times
  without `-race` on two cores as the release job does. **The tag follows the local run at once**: no wait for the CI run
  on `main`; a release run that fails is fixed and the tag set anew on the fixed commit (nothing is published before
  the release run is green) (mira-app's `docs/spec/tests.md`, rule 10).
- **Every test run gets a small deadline** (`go test -timeout`): 120 s with `-race` (`scripts/check.sh`, CI) and
  60 s without (release), never Go's default of ten minutes per package. Hunting a hanging test, `-timeout 20s`
  names it in the panic's header after twenty seconds.
- Push and tags only to `origin` (miraassist).
