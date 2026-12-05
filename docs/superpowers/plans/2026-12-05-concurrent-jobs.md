# Concurrent Sampling Jobs Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the bridge run several `/sample` jobs at once, capped by a `max_threads` setting (default 4), instead of serialising every job behind one worker thread.

**Architecture:** Replace the single worker thread in `JobStore` with a fixed pool of daemon threads that all consume the one shared `queue.Queue` (stdlib only, no new dependency). The pool is sized by `max_threads`, a new bridge-scope number setting hot-applied on save via the existing `apply_runtime_settings`. Shrinking the pool sends a `None` sentinel per surplus worker; growing the pool spawns more workers.

**Tech Stack:** Python 3 (stdlib only — `queue`, `threading`, `subprocess`), the existing `JobStore` and `app_settings` module.

**Spec:** User requirement this turn (multiple tabs POST `/sample` concurrently; add `max_threads`, default 4, queueing beyond the cap). No standalone design doc yet; the decisions are recorded inline below.

## Global Constraints

- Stdlib only, no new dependencies (bridge module docstring).
- `tools/settings.py` `SCHEMA` is the single source of truth shared by tool, widget, card, and bridge.
- `max_threads` is `scope: "bridge"`, `section: "bridge"` so it hot-applies to a running server via `apply_runtime_settings` (bridge/spottytube_bridge.py:757) with no card re-mount or bridge restart.
- Any new setting fixes four places in one change: the `SCHEMA` entry, the `help` string (on-hover doc, >=20 chars), the README `## Settings` bullet, and the settings tests (SKILL.md:145-146).
- Tests run with `python3 -m unittest discover -s tests -t .`; a single module with `python3 -m unittest tests.<mod>`.
- Strict TDD: write the failing test, watch it fail, implement the minimum, watch it pass, commit.
- Settings tests must not leak into the shared test `settings.json`: perturbing tests save the original and restore it (see tests/test_bridge.py:154-172 and `TempSettingsCase`).

## Review Focus

1. `max_threads` arrives in the JSON POST as a float (JSON number) and could be 0, negative, or huge — must be coerced to int and clamped/refused, never crash the pool. -> Task 1 range + coercion test; Task 3 passes `int(...)` to `resize`.
2. Shrinking the pool while jobs are queued or running must not drop a job or deadlock — sentinels sit behind queued jobs in FIFO order, so jobs drain first. -> Task 2 `test_resize_shrinks_the_pool` asserts peak 1 AND all jobs reach done.
3. A burst of simultaneous `/sample` POSTs must each get a distinct job id and a terminal status. -> Task 2 parallel test asserts distinct ids and `done`.
4. `max_threads` at its minimum (1) must still process every job — no starvation. -> Task 2 resize-shrink test uses 1.
5. Saving an unrelated setting must not churn the pool — `resize` at the current size is a no-op. -> Task 3 resize guard; Task 2 grows-only/shrinks-only tests.

---

### Task 1: Add the `max_threads` setting (schema + README)

**Files:**
- Modify: `tools/settings.py` (add one `SCHEMA` entry after `usb_port`, which ends at line 298)
- Modify: `README.md` (add one bullet under `### Bridge and paths`, after `usb_port`)
- Test: `tests/test_settings.py`

**Interfaces:**
- Produces: `max_threads` key in `settings.FIELDS` and `settings.load()["max_threads"]`, `{"key": "max_threads", "section": "bridge", "scope": "bridge", "label": "Concurrent jobs", "control": "number", "min": 1, "max": 16, "step": 1, "default": 4, "help": "..."}`. Later tasks read `load()["max_threads"]` and `FIELDS["max_threads"]["default"]`.

- [x] **Step 1: Write the failing test**

Add to `tests/test_settings.py` (in `TestSchema`):

```python
def test_max_threads_defaults_and_bounds(self):
    field = st.FIELDS["max_threads"]
    self.assertEqual(field["default"], 4)
    self.assertEqual(field["min"], 1)
    self.assertEqual(field["max"], 16)
    self.assertEqual(field["step"], 1)
    self.assertEqual(field["section"], "bridge")
    self.assertEqual(field["scope"], "bridge")
    self.assertEqual(field["control"], "number")
```

And add a coercion/range assertion to `test_number_coercion_and_rounding` (or a new test): `max_threads` of `4.7` coerces to `5`, and a `0` value is refused by `validate()`.

- [x] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests.test_settings -v`
Expected: FAIL — `KeyError: 'max_threads'` in the new test; and the README-parity test fails once the field lands in `SCHEMA` but not README. (Run the README-parity test after Step 3 to confirm the second RED, then Step 4 makes it GREEN.)

- [x] **Step 3: Add the `max_threads` entry to `SCHEMA` in `tools/settings.py`**

Insert after the `usb_port` entry (line 298). Exact field values from the Interfaces block. `help` text (>=20 chars): explain that this many sampling jobs run at once and further jobs queue, and that more threads run more concurrent ffmpeg/aubio jobs at the cost of CPU, cache and tape contention.

- [x] **Step 4: Add the README bullet under `### Bridge and paths`**

Add after the `usb_port` bullet (README.md around line 457):

```
- `max_threads` (`4`) — how many sampling jobs run at once; further jobs queue.
  More threads run more concurrent ffmpeg/aubio jobs, at the cost of CPU, cache
  and tape contention. Applied to the running bridge on save.
```

- [x] **Step 5: Run `tests.test_settings` until it passes**

Run: `python3 -m unittest tests.test_settings -v`
Expected: PASS (including the README-parity test).

- [x] **Step 6: Commit**

```bash
git add tools/settings.py README.md tests/test_settings.py
git commit -m "feat(settings): max_threads caps how many sampling jobs run at once"
```

---

### Task 2: Run jobs on a configurable pool and support resize

**Files:**
- Modify: `bridge/spottytube_bridge.py` — the `JobStore` class (constructor ~225-236, `_run_forever` ~271-294) and the module docstring serialisation note (lines 28-29)
- Test: `tests/test_bridge.py`

**Interfaces:**
- Consumes: `run_tool(argv, timeout)` returning an object with `.stdout`, `.stderr`, `.returncode` (already defined in the module).
- Produces (exact signatures later tasks rely on):
  - `JobStore.__init__(self, tool, python=None, timeout=JOB_TIMEOUT_SECONDS, max_threads=4, run=run_tool)` — stores `self.max_threads`, spawns `max_threads` daemon worker threads all running `_run_forever`.
  - `JobStore.resize(self, new_count: int) -> None` — sets `self.max_threads`; grows by spawning workers, shrinks by putting `(current - new_count)` `None` sentinels on the queue; no-op when unchanged. Clamp `new_count` to at least 1.
  - `JobStore._run_forever(self) -> None` — loop `item = self._queue.get()`; if `item is None`, return (sentinel); else unpack `(job_id, argv)` and process exactly as today.

- [x] **Step 1: Write the failing tests**

Add a `TestJobStoreConcurrency` class to `tests/test_bridge.py` (unit-level, no HTTP). Helper: a fake `run` that records peak active concurrency under a lock and sleeps ~0.05s, returning `subprocess.CompletedProcess(argv, 0, '{"ok": true}\n', "")` so jobs reach `done`. Helper `wait_idle(store)` polls `store.pending() == 0` with a deadline.

```python
def test_jobs_run_parallel_up_to_max_threads(self):
    # max_threads=4, submit 6 jobs -> peak == 4, all six status "done", 6 distinct ids

def test_excess_jobs_queue(self):
    # max_threads=3, submit 5 jobs -> peak == 3, all five "done"

def test_resize_grows_the_pool(self):
    # max_threads=1, resize(4), submit 4 jobs -> peak == 4

def test_resize_shrinks_the_pool(self):
    # max_threads=4, resize(1), submit 3 jobs -> peak == 1, all three "done"
```

Each test also asserts `store.max_threads` equals the expected final value.

- [x] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests.test_bridge.TestJobStoreConcurrency -v`
Expected: FAIL — `max_threads`/`resize`/`run` are unexpected keyword arguments, tests error out.

- [x] **Step 3: Implement the pool in `JobStore`**

Rewrite the single worker into a pool: add the `max_threads` and `run` parameters, a private `_spawn(count)` that starts daemon worker threads, `resize()` as specified, and the `None`-sentinel early-return in `_run_forever`. Replace the direct `run_tool(...)` call with `self._run(argv, timeout=self.timeout)`. Update the `JobStore` docstring and the module docstring serialisation note (lines 28-29) to state that concurrency is capped by `max_threads` rather than hard-serialised.

- [x] **Step 4: Run `tests.test_bridge` until it passes**

Run: `python3 -m unittest tests.test_bridge -v`
Expected: PASS (existing single-worker-behavior tests must still pass; there are none that assert serialisation, so the 4-worker default is safe).

- [x] **Step 5: Commit**

```bash
git add bridge/spottytube_bridge.py tests/test_bridge.py
git commit -m "feat(bridge): run sampling jobs on a max_threads-capped worker pool"
```

---

### Task 3: Wire `max_threads` into startup and hot-apply

**Files:**
- Modify: `bridge/spottytube_bridge.py` — `BridgeServer.__init__` (~line 810) and `apply_runtime_settings` (~line 757)
- Test: `tests/test_bridge.py`

**Interfaces:**
- Consumes: `JobStore(tool=..., python=..., max_threads=...)`, `JobStore.resize(int)`, `app_settings.load()["max_threads"]`.
- Produces: a running bridge whose pool size tracks the saved `max_threads`, both at startup and on the next settings POST.

- [x] **Step 1: Write the failing integration tests**

Add to a `ServerCase` subclass in `tests/test_bridge.py` (mirror the save/restore pattern at lines 154-172):

```python
def test_saving_max_threads_resizes_live_pool(self):
    original = bridge.app_settings.load()
    try:
        self.request("/settings", method="POST", body={"max_threads": 1})
        self.assertEqual(self.server.store.max_threads, 1)
        self.request("/settings", method="POST", body={"max_threads": 5})
        self.assertEqual(self.server.store.max_threads, 5)
    finally:
        bridge.app_settings.save(original)
```

Also `test_bridge_starts_with_default_pool`: assert `self.server.store.max_threads == bridge.app_settings.FIELDS["max_threads"]["default"]` on a fresh server.

- [x] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests.test_bridge -v`
Expected: FAIL — `store.max_threads` stays 4 regardless of the POST (startup wiring and `apply_runtime_settings` not yet updated).

- [x] **Step 3: Implement the wiring**

In `BridgeServer.__init__`, pass `max_threads=app_settings.load()["max_threads"]` to `JobStore`. In `apply_runtime_settings`, add `bridge.store.resize(int(cfg["max_threads"]))` alongside the existing `tool`/`usb_port` application.

- [x] **Step 4: Run the full suite**

Run: `python3 -m unittest discover -s tests -t .`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add bridge/spottytube_bridge.py tests/test_bridge.py
git commit -m "feat(bridge): hot-apply max_threads to the running job pool"
```

---

## Self-Review Notes

- Spec coverage: concurrency (Task 2), `max_threads` setting default 4 (Task 1), queue-beyond-cap (Task 2), settings includes max_threads and is hot-applied (Task 3). All three requirements have an owning task.
- Type consistency: `resize(int)` everywhere; `max_threads` is int after schema coercion and is forced via `int()` in the wire-up.
- Review Focus lines 1-5 each map to a test in Task 1, 2, or 3 as noted.
- Proportion: the plan specifies signatures, field values, test names and assertions; bodies are left to the implementer where the tests determine them.
