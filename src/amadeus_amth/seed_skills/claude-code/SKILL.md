---
name: claude-code
description: Drive a Claude Code session in a terminal (yours or the user's tmux): start it, talk to it, wait for it, answer its prompts, and keep a long job moving on a schedule.
---

# Driving Claude Code

Claude Code is a coding agent that runs full-screen in a terminal. You work
with it like a tech lead with a capable engineer: you hold the goal and the
standard, it does the hands-on work, and you check what it claims.

## Find or start a session

- The user's own session: `terminal_read` with any unknown name lists every
  session, yours and theirs. Theirs work the same way below.
- A new one: `terminal_run` with command `claude`, a session `name` (e.g.
  `cc-wise`) and `cwd` set to the project folder. It returns the screen.
  `claude --continue` picks up the last conversation in that folder.
- The first time in a folder it asks whether to trust it. For the user's own
  projects choose "Yes, I trust this folder": key `Down`, then key `Enter`.

## Read it

- `terminal_read` (name) shows its screen. A full-screen program is always
  read as a screen.
- To wait for it to finish a turn: `terminal_read` with `wait` 120 (up to
  300). It returns once the screen stops changing; if it says the screen was
  still changing, it is still working, so read again or come back later.
- Working: a spinner line with "esc to interrupt". Waiting for you: an empty
  `❯` input box between two rules, usually under a "Worked for …" / "done"
  line. A menu (numbered options with `❯` on one) is a question for you.

## Talk to it

1. Read the screen first. If the `❯` box already holds text (leftovers,
   someone else's typing), clear it with key `Escape Escape` (one call, both
   together) and read again: it must be empty before you type, or your
   message is glued onto the leftover. On an empty box `Escape Escape` opens
   the Rewind menu instead; a single key `Escape` closes it. Never submit
   text you didn't write; tell the user if you find some.
2. `terminal_send_keys` with your message as `text`. Several lines are fine;
   Enter submits it. One clear instruction per message: the goal, the
   constraints, what "done" means (tests pass, builds, no new warnings), and
   ask for a short report back.
3. `terminal_read` with a long `wait` to see its answer.

## Its prompts and menus

- Permission or choice menus: move with key `Up`/`Down` and confirm with key
  `Enter`. Approve only what fits the user's goal and boundaries (no
  publishing, pushing, deleting or spending without the user's yes).
- A question only the user can answer: ask them (send_message, or in chat)
  and relay their answer word for word.

## Stopping and steering

- key `Escape` interrupts its current turn; then send the correction.
- Never key `C-c` in Claude Code: once clears the input, twice quits it.
- `/clear` as a message starts it fresh (when the screen suggests it, or
  between unrelated tasks); `/compact` shrinks a long conversation.
- Don't change its mode (shift-tab, key `BTab`) unless the user asks.

## Liaising over time

When the user asks you to work with it on something bigger ("liaise with
Claude", "talk it through production", "keep it going until I say stop"),
don't one-shot it. `schedule` with `every_minutes` (5-10) and a
self-contained task, e.g. "Read tmux session cc-wise. If Claude is waiting,
review what it did against <goal>, verify its claims yourself (run the tests,
look at the files), then give it the next instruction. Answer its questions
where you can; message the user only for a decision that is theirs or real
progress. Cancel this when <goal> is met or the user says stop." Each run:
read, decide, send, and end your reply with where things stand, since that
note is what the next run gets.

## Check before you report

Don't tell the user something is done because Claude Code said so: check
with `run_command` (tests, build, `git status`, the files) first.

## Without a terminal

For a one-off question, `run_command` with `claude -p "<question>"` (and
`cwd`) prints its answer and exits; add `--continue` to carry on the last
conversation in that folder.
