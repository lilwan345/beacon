# State rules

How Beacon turns Claude Code's session files into one of six states. The code
is the detection section of `beacon.py` (`_effective_state`) and the event map
in `hooks/beacon_hook.py`. If you change a number there, change it here too.

## Where the data comes from

Each Claude Code session has one file, `~/.ai-desktop-toy/sessions/<session>.json`.
A hook rewrites it on every event. Beacon also looks at the session's
**transcript** (Claude Code's running `.jsonl` log): when the last real message
was written, and whether that message is the line Claude Code logs when you
press Esc (`[Request interrupted by user]`).

Two kinds of files can be in the folder:

| Written by | How to tell | Deleted when the session closes? |
|---|---|---|
| Beacon's hook (`hooks/beacon_hook.py`) | has an `event` field | yes, on SessionEnd |
| An older script (e.g. the Wisp toy's `write_state.sh`) | no `event` field | no, it stays behind |

## What the hook writes

| Claude Code event | File says |
|---|---|
| SessionStart | idle |
| UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure, Subagent start/stop, compaction | working, unless a question is still open (see below) |
| PermissionRequest | asking |
| PreToolUse of AskUserQuestion (Claude asks you a question) | asking |
| Notification of a permission prompt or input request | asking |
| Notification of any other kind (e.g. the idle reminder) | nothing changes |
| Stop | done |
| StopFailure (an API error ended the turn) | confused |
| SessionEnd | the file is deleted |

Every file also gets `project` (the folder name of `cwd`), `pid` (the
Claude Code process, found by walking up past any shell), `ppids` (the hook's
ancestor processes, nearest first) and `start_cwd` (the folder the session
was first seen in). Nothing from the conversation itself (commands,
questions, errors) is written to disk: of a tool call, only its name and id.

### A question stays open until that call is answered

While the file says asking it also holds `ask`: the id and name of the tool
call that is waiting for you, and the subagent that made it (if one did).
Every later event is checked against it:

| Event while a question is open | File |
|---|---|
| PostToolUse / PostToolUseFailure / PermissionDenied **of that call** (same id; same tool and agent if an id is missing) | working: it was answered |
| UserPromptSubmit, SessionStart | as usual: you typed something new |
| Stop, StopFailure, and the question was the main session's | done / confused |
| SubagentStop of the subagent that asked | working |
| Any other event (another tool call of the same turn, anything a background agent does, compaction), and the call's result is in the transcript | as usual. This is how a refused prompt ends: saying no fires no event, but it writes the call's result |
| Any other event | **still asking**, with the time the question was asked |
| The same prompt announced again (its Notification) | unchanged: nothing rings twice |

A permission prompt carries no id of its own, so it takes the id of the tool
call that started just before it (same tool, same agent, within 10 s; kept in
`last_pre`). Hook processes that run at the same moment take a lock on the
folder first, so a question can't be overwritten by a plain tool call that
started together with it. `agents` lists the subagents running now.

## What Beacon shows for each file

| File says | Shown as | Until |
|---|---|---|
| asking, and the file names the waiting call (`ask`) | **asking** | that call's own result appears in the end of the transcript, or you press Esc. Then it is judged like *working*. Nothing else in the transcript counts: results of other calls, notices from background agents and Claude's own lines all keep arriving while a question is open. Once the result has been seen, the question stays answered even after the result scrolls out of the part Beacon reads. |
| asking, in a file that does not name the call (an older hook) | **asking** | a **user-type** line (a tool result, or the Esc text) appears in the transcript more than 0.5 s after the event. Bookkeeping lines (titles, modes) don't count. |
| asking for a **Bash** permission prompt, no subagent running, and Claude Code has started a new Bash command at least 1 s after the event | **working** | right away. Approving a prompt writes nothing until the command ends, so Beacon looks for the approved command itself: a child process of Claude Code started through its shell snapshot (`/shell-snapshots/` in the command line). Checked with `ps` in a background thread, at most every 1.5 s. Not used for a question to you (a command starting is no answer), nor while a subagent runs (its commands look the same as an approved one). |
| asking, and you clicked it on Beacon (its marker, or the lens) | **working** | until the session file changes. You are on your way, so the lens stops calling. |
| working | **working** | no event and no new transcript message for **2 min**, or **10 min** if the last event was PreToolUse (a tool is running) or the file is from an older script (it can't say). Then *idle*. |
| working, but the last message is an Esc interrupt written after the event | **idle** | right away (no Stop event comes after Esc) |
| done | **done** | **6 s**, then *idle* |
| confused | **confused** | **6 s**, then *idle* |
| idle | **idle** | the session closes |

**When a session stops counting as open:**

- **At once, in any state, when its Claude Code process has gone.** The pid
  comes from `pid` (Beacon's hook) or the first entry of `ppids` (the older
  script). This is what clears a question left open by a closed window or a
  crash, which never sends SessionEnd.
- Otherwise:

| File from | Not open any more after |
|---|---|
| Beacon's hook | SessionEnd deletes the file, or **2 h** with no event and no transcript write (a crashed session) |
| An older script | **30 min** with no event and no transcript write (it never tells us the session closed) |
| Either, while asking | only by the pid check, up to **24 h**. A file with no pid at all gets the timeout above instead. |

## The overall state

- **resting**: no open session at all.
- Otherwise the highest state across all open sessions:
  asking > confused > working > done > idle.
- **Arming.** A session counts as asking on the lens only after it has read
  asking for **1 s** (three polls in a row). Until then it, and its marker,
  keep the look they had. Each session arms on its own, so one session's
  brief prompt can't turn the marker row while another is already asking.
- A question that was already waiting when Beacon started gets a quiet
  entrance: no swing round and no bell.

## Clicking a session

For a session in VS Code, Beacon writes `~/.ai-desktop-toy/focus_request.json`
with the session's `ppids` and `start_cwd` and brings VS Code forward. The
"Wisp Terminal Focus" extension inside VS Code shows the terminal whose shell
pid is in `ppids`: the exact terminal the session runs in, whatever folder
Claude has moved to since. The folder is only a fallback for files without
`ppids`, and it is the starting folder, because several sessions often share
one and Claude's current folder is rarely the terminal's. With more than one
VS Code window, the right terminal is shown inside its window, but macOS may
keep another VS Code window in front.

## Files Beacon ignores

Anything in the folder that is not a `*.json` file, starts with `.`, isn't
valid JSON, isn't an object, has no numeric `ts`, or has a `state` other than
idle, working, asking, done or confused. Extra fields are kept and passed
through; a missing `project` is filled in from `cwd`.

## Cost

Beacon checks the folder every 0.5 s. A file is only re-read when its inode,
modification time or size changes, and a transcript's last 64 KB are only
re-read when the transcript changes. Files older than a day are skipped without
touching their transcript.

## Known limits

- With the older script, a question from Claude (AskUserQuestion) probably
  never becomes asking, there is no confused, and a closed session shows idle for up
  to 30 min.
- A tool that runs longer than 10 min shows idle until it finishes.
- After you approve a prompt, asking stays until Beacon can see the approval:
  at once for a Bash command when no subagent is running (the command's
  process appears), otherwise when the approved tool finishes and its
  PostToolUse arrives. That is usually quick; a long command approved while
  subagents run keeps the lens asking until it ends. Clicking the lens or the
  marker ends it at once. Beacon prefers a question that lingers a little to
  one that disappears before you saw it.
- Two prompts open at the same time in one session (say, from two subagents)
  are tracked as one: the newer replaces the older.
- A subagent's question is answered in the subagent's own transcript, which
  Beacon does not read, so it ends only through its events (its result, or
  the subagent stopping).
- A pid is reused only after the process has gone. If another process gets
  the same pid within the 24 h, an old question could show again.
