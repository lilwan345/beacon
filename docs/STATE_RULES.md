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
| PermissionRequest | asking (reason: the tool and command, e.g. `Bash: npm run build`) |
| PreToolUse of AskUserQuestion (Claude asks you a question) | asking (reason: the question's first line) |
| Notification of a permission prompt or input request | asking (reason: the message) |
| Notification of any other kind (e.g. the idle reminder) | nothing changes |
| Stop | done |
| StopFailure (an API error ended the turn) | confused |
| SessionEnd | the file is deleted |

Every file also gets `project` (the folder name of `cwd`). Reasons are one
line, at most 80 characters.

## What Beacon shows for each file

| File says | Shown as | Until |
|---|---|---|
| asking | **asking** | a user or assistant message appears in the transcript more than 0.5 s after the event (you answered, or it was auto-approved). Then it is judged like *working*. Bookkeeping lines (titles, modes) don't count as an answer. Dropped after **24 h**. |
| working | **working** | no event and no new transcript message for **2 min**, or **10 min** if the last event was PreToolUse (a tool is running). Then *idle*. |
| working, but the last message is an Esc interrupt written after the event | **idle** | right away (no Stop event comes after Esc) |
| done | **done** | **6 s**, then *idle* |
| confused | **confused** | **6 s**, then *idle* |
| idle | **idle** | the session closes |

**When a session stops counting as open** (anything except asking):

| File from | Not open any more after |
|---|---|
| Beacon's hook | SessionEnd deletes the file, or **2 h** with no event and no transcript write (a crashed session) |
| An older script | **30 min** with no event and no transcript write (it never tells us the session closed) |

## The overall state

- **resting**: no open session at all.
- Otherwise the highest state across all open sessions:
  asking > confused > working > done > idle.

## Files Beacon ignores

Anything in the folder that is not a `*.json` file, starts with `.`, isn't
valid JSON, isn't an object, has no numeric `ts`, or has a `state` other than
idle, working, asking, done or confused. Extra fields are kept and passed
through; missing `project` and `reason` are filled in (`project` from `cwd`,
`reason` empty).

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
