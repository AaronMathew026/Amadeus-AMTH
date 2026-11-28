# The rcfile for Amadeus's tmux sessions (tools/tmux.py): the user's own bash
# setup, so an attached session looks like their usual terminal, plus what
# the agent needs to drive it.

[ -f ~/.bashrc ] && . ~/.bashrc

# A pager waiting for a keypress would hang the agent's command until its
# timeout.
export PAGER=cat GIT_PAGER=cat SYSTEMD_PAGER=cat MANPAGER=cat
export DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1

# The agent's commands stay out of the user's ~/.bash_history.
unset HISTFILE

# Before every prompt, an invisible OSC escape carrying the last command's
# exit status. It is how the agent knows a command has finished: tmux
# swallows the sequence on screen, pipe-pane passes it through to the log.
__amth_mark() { printf '\033]777;amth;%s\007' "$?"; }
PROMPT_COMMAND="__amth_mark${PROMPT_COMMAND:+;$PROMPT_COMMAND}"
