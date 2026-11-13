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
| UserPromptSubmit, PreToolUse, PostToolUse, PostToolUseFailure, Subagent start/stop, compaction | working |
| PermissionRequest | asking |
| PreToolUse of AskUserQuestion (Claude asks you a question) | asking |
| Notification of a permission prompt or input request | asking |
| Notification of any other kind (e.g. the idle reminder) | nothing changes |
| Stop | done |
| StopFailure (an API error ended the turn) | confused |
| SessionEnd | the file is deleted |

Every file also gets `project` (the folder name of `cwd`) and `pid` (the
Claude Code process, found by walking up past any shell). Nothing from the
conversation itself (commands, questions, errors) is written to disk.

## What Beacon shows for each file

| File says | Shown as | Until |
|---|---|---|
| asking | **asking** | a **user-type** line (a tool result, or the Esc text) appears in the transcript more than 0.5 s after the event: you answered, or it was auto-approved. Then it is judged like *working*. Claude's own lines don't count (they can keep streaming in after the prompt opens), nor do bookkeeping lines (titles, modes). If the end of the transcript holds no user line at all (e.g. one huge line), it stays asking. |
| asking, and Claude Code has started a new Bash command at least 1 s after the event | **working** | right away. Approving a prompt writes nothing until the command ends, so Beacon looks for the approved command itself: a child process of Claude Code started through its shell snapshot (`/shell-snapshots/` in the command line). Checked with `ps` in a background thread, at most every 1.5 s. |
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
- If Claude makes several tool calls at once and one needs permission while
  another finishes, the finished one's PostToolUse overwrites the file with
  working, so the asking can be missed. Precision over recall: Beacon prefers a
  missed asking to a false one.
- A tool that runs longer than 10 min shows idle until it finishes.
- After you approve a prompt for anything other than a Bash command (an MCP
  tool, a web fetch), asking stays until that tool finishes and its
  PostToolUse arrives. These are usually quick. Clicking the lens or the
  marker ends it at once.
- If Claude Code starts a different Bash command (say, from a subagent) while
  a prompt is open, Beacon takes it for the approval and drops the asking
  early: a missed asking, never a false one.
- A pid is reused only after the process has gone. If another process gets
  the same pid within the 24 h, an old question could show again.
