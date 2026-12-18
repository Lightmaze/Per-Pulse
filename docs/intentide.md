# Intentide

Intentide is the new, independent IDCA (Intent-Driven Continuous Agent) core.
Its awake loop continues after every model response. A response is one step in
a life, and an activity has a sampled number of steps. The agent can revise its
weighted activity policy and intentions, finish an activity, create materials,
read, set an alarm, or deliberately sleep.

The implementation lives in `src/intentide`. It imports none of the legacy
Pulse runtime. Existing Per Pulse data remains in its original location;
Intentide has its own subject database and materials directory. The reconstruction
will replace the product entry point after the new user journey and sustained
operation are verified.

## Run and participate

The initial host supports Linux and macOS with Python 3.12 or later. The
`intentide` command is included in the Python package. From a source checkout,
run `npm --prefix web ci`, build the packaged clients with
`npm --prefix web run build` and `npm --prefix web run build:intentide`, then
install the project with `python -m pip install .`.
After secure model access is configured, start the host with an explicit model:

```bash
intentide serve --model MODEL_ID
```

The local app listens on port 3000. A new subject starts awake; `--paused` starts
it paused. A returning subject respects its saved mode, including a human pause
or stop. `--data-dir` selects a separate subject and its materials directory.
The host uses an OS file lock to prevent two servers from running one subject.
Without configured model access, the workspace opens paused and remains
available for reading materials, messages and history.

Choose **Browse files** to explore the materials directory, including work from
earlier activities. Folders and paged listings remain available while a file is
open; closing the reader returns to the same listing and keyboard position.

Use **Direction** to keep a goal or standing preference across activities. You
can edit or clear it at any time. It stays visible to the model even when the
original conversation leaves its recent history; the agent's own **Intentions**
remain separate and revisable. Saving a direction preserves the current mode
and sleep plan. Messages continue to guide the current work without
automatically becoming standing instructions.

You can also participate from a terminal:

```bash
intentide status
intentide message "Explore the materials, then choose a direction worth pursuing."
intentide pause
intentide resume
intentide stop
intentide events --after 0 --limit 100
```

The provider uses the Responses API, a configured `OPENAI_API_KEY` (or
`openai_api_key` environment binding), and an
explicit `--model` or `INTENTIDE_MODEL`. Credentials are never written to the
subject database. Use the secure key setup flow for provisioning.

## Runtime contract

- **Awake:** complete a model step, persist its decision, dispatch independent
  actions, then immediately begin the next step. There is no hourly scheduler.
- **Pending:** an action has its own identity and lifetime. Its completion adds
  an observation; it does not force a return to an obsolete activity.
- **Sleeping:** sample a wake time once and save it with the reason. Restarting
  the process preserves that time. Human messages can wake a sleeping subject.
  On waking, continue the current activity if it has steps left; otherwise,
  sample the next activity from the current policy.
- **Paused:** dispatch no new model calls or actions. Existing actions settle.
  Incoming messages remain durable and do not override the human control.
- **Stopped:** prevent new work and cancel queued actions. Request cancellation
  of running work. An already submitted file write finishes and records its real
  result; another write to the same target waits for it. An interrupted external
  effect with no confirmed result becomes `outcome_unknown` and is never
  automatically replayed.

The same SQLite transaction saves the subject decision, observations and
prepared actions. Dispatch follows commit. A crash between an external effect
and its receipt is represented honestly as an unknown outcome. The subject can
inspect the resulting world before choosing another action.

Graceful host shutdown settles each outstanding model request once in the event
history. A reply received before or during cancellation becomes `cycle.discarded`,
retaining reported usage and available response identity without applying its
decision or changing the saved mode, intentions, activity or observation cursor.
Cancelled or failed requests without a reply record unknown usage, not zero.
Terminal records carry a local request ID; empty reply usage is also marked
unknown. This accounting covers requests settled by the running host, not usage
reconciliation after a process crash.

An alarm records its absolute deadline when dispatch starts. A host restart
retains that deadline; an overdue reminder is delivered once, with its original
deadline and actual delivery time in the receipt. Already-started alarms keep
their deadlines through Pause or Sleep. Their results become observations and
do not wake a sleeping subject. Stop cancels pending reminders.

`set_policy` changes the distribution for the next activity, leaving the
current activity intact. Every selection records the policy version, candidate
weights and sampled activity. `finish_activity` requests another selection;
`sleep` explicitly suspends cognition until the persisted wake time.

The human direction is saved with its own version and a `human.direction` event.
Updating or clearing it invalidates an in-flight model decision; already
submitted actions retain their normal completion semantics. Concurrent editors
must resolve a version conflict before replacing another edit. The direction is
included in every model input and can only be changed through the human control
surface. `set_intentions` changes the agent's own plans.

New observations and a contiguous working history share a 48,000-character
budget, with new observations delivered
first. Complete small events retain their original fields; larger events carry
an explicitly marked JSON excerpt and an exact `recall_event` continuation cursor.
`recall_event` retrieves any retained event in character ranges. Files provide
longer-form notes and artifacts. `list_files` returns complete entries in bounded
pages; pass `next_after` as `after` to continue through the directory. The model
receives pending identities and visible queue capacities, so it can work on
something else while a tool or an alarm remains pending.

## Module boundaries

| Module | Owns |
| --- | --- |
| `domain.py` | Subject values, policy validation and sampling |
| `store.py` | Transactions, ordered facts and action receipts |
| `runtime.py` | Continuous activity, independent actions and human control |
| `provider.py` | One cancellable Responses API request |
| `actions.py` | Workspace files, public web reads and alarms |
| `python_sandbox.py` | Isolated Python execution and container cleanup |
| `app.py`, `cli.py` | The user's control surface and process lifetime |

The default host runs at most eight I/O actions concurrently and keeps at most
64 actions pending, including alarms. Alarms wait independently without taking
I/O slots. Saturation is returned as an explicit tool result; it does not stop
cognition. A sleep request defers to any human message that arrived after the
model's input snapshot, allowing the next step to receive it immediately.
Public web reads retain at most 2 MiB and time out after
30 seconds. Transient model failures back off and honor the provider's retry
advice. Permanent provider failures pause with a visible error.

## Execute Python materials

When a local Docker daemon, the `runsc` runtime, and the pinned Python image are
available, the host adds `run_python` to the subject's tools. The script and any
explicitly selected input files are copied into an isolated working directory.
The result records their digests, the exit code, captured output, duration and
any termination requested by the host. Open a Python entry in the journal to
read its complete retained receipt.

The host uses the local Unix socket `/var/run/docker.sock` and this image:

```bash
docker pull python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
```

Configure Docker's `runsc` runtime before starting Intentide. `intentide status`
includes Python availability and the reason when the local setup is incomplete.

The initial execution profile supports Python's standard library in one process:
256 KiB of input files, 128 MiB of guest address space, two CPU seconds, a
30-second host deadline and 64 KiB of combined output. The container uses
gVisor, a read-only root, private temporary storage and no network or host
mounts. Scripts can import other explicitly supplied Python files. Temporary
files remain within the execution; stdout and stderr return to the subject.

Container identity is saved before execution starts. Cancellation cleans up the
identified container, and restarting the host reconciles unfinished cleanup
before new Python work. If a create response was lost, a missing name remains
pending for later reconciliation: the daemon may still create that container.
Such a container has not been started, so independent Python work remains
available; each new execution rechecks a bounded batch of these pending names.
Unconfirmed cleanup of a known container keeps Python unavailable while other
activities continue. The host deadline
requires the host to remain running; a host crash is recovered through the saved
container identity. Guest address-space limits do not bound gVisor's aggregate
host memory usage.

File writes to the same resolved target run in order. Stop and host shutdown
retain a submitted write until the filesystem returns its result, including
when cancellation is requested more than once. A stalled filesystem can therefore
delay shutdown; releasing that write early would allow it to overwrite later work.

## Verification

Run the focused correctness checks with:

```bash
python -m pytest tests/intentide -q
```

These tests use explicit provider substitutes and HTTP fixtures while exercising
real SQLite transactions and the runtime. They check continuous activity,
nonblocking actions, sampled sleep recovery, human controls, uncertain effects,
provider protocol failures, workspace boundaries and the local API.

The goal's 24-hour acceptance run requires an actual 24 hours of real provider
and tool execution. It must retain startup/shutdown facts, action receipts,
model usage, activity selections, sleep plans, human controls and useful
materials. Process outages are recorded as outages, not as agent sleep.
