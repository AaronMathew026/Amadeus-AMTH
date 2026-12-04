"""The file tools after the merge, and the terminal policy's approval band."""

import pytest

from amadeus_amth import approvals
from amadeus_amth.tools import ask_tool, message_tool, terminal_linux, workspace_tool as ws
from amadeus_amth.tools.terminal_linux import AccessLevel, TerminalError, check_command, risky_reason


# ---- files ----

def test_list_files_covers_the_old_tools(workspace):
    ws.write_file("notes/2026-11-29_plan.md", "deadline friday")
    ws.write_file("notes/sub/idea.txt", "x")
    assert ws.list_files("notes") == "sub/\n2026-11-29_plan.md"
    assert ws.list_files("notes", recursive=True) == "2026-11-29_plan.md\nsub/idea.txt"
    assert ws.list_files("notes", recursive=True, pattern="*.md") == "2026-11-29_plan.md"
    assert ws.list_files("missing") == "'missing' does not exist."
    assert "is a file" in ws.list_files("notes/sub/idea.txt")
    # the old names still work for old playbooks
    assert ws.FUNCTIONS["file_exists"]("notes") == "True"
    assert "2026-11-29_plan.md" in ws.FUNCTIONS["read_directory"]("notes")
    assert "sub/idea.txt" in ws.FUNCTIONS["search_files"]("*.txt")
    advertised = {s["function"]["name"] for s in ws.SCHEMAS}
    assert advertised == {"read_file", "write_file", "edit_file", "list_files", "grep_files", "move_file", "delete_file"}


def test_edit_file_wants_a_unique_match(workspace):
    ws.write_file("a.md", "one two one")
    assert "appears 2 times" in ws.edit_file("a.md", "one", "three")
    assert ws.edit_file("a.md", "one two", "uno two").startswith("Replaced 1")
    assert ws.edit_file("a.md", "one", "1", replace_all=True).startswith("Replaced")
    assert ws.read_file("a.md") == "uno two 1"
    assert ws.edit_file("a.md", "absent", "x").startswith("Error")


def test_read_file_is_capped(workspace):
    ws.write_file("big.txt", "z" * (ws.MAX_READ_CHARS + 50))
    text = ws.read_file("big.txt")
    assert len(text) < ws.MAX_READ_CHARS + 200 and "50 more characters" in text


def test_paths_stay_in_the_workspace(workspace):
    assert ws.read_file("../outside.txt").startswith("Error")


# ---- terminal approvals ----

@pytest.mark.parametrize("command", [
    "rm -rf build", "rm -r old/", "git push --force origin main", "git reset --hard HEAD~1",
    "git clean -fd", "pkill python", "kill -9 1234", "find . -name '*.pyc' -delete",
    "chmod -R 777 site", "cd x && rm -rf dist",
])
def test_risky_commands_need_approval(command):
    assert risky_reason(command, AccessLevel.MEDIUM)


@pytest.mark.parametrize("command", [
    "rm notes.txt", "ls -r", "grep -r rm notes", "git push origin main", "git status",
    "echo 'rm -rf build'", "find . -name '*.py'",
])
def test_ordinary_commands_do_not(command):
    assert risky_reason(command, AccessLevel.MEDIUM) is None


def test_unrestricted_asks_for_admin_commands_instead_of_running_them():
    assert risky_reason("sudo apt install htop", AccessLevel.UNRESTRICTED)
    with pytest.raises(TerminalError, match="refused at MEDIUM"):
        check_command("sudo apt install htop", AccessLevel.MEDIUM)


def test_approval_flow_through_check_command():
    token = approvals.interactive.set(True)
    try:
        with pytest.raises(TerminalError) as refused:
            check_command("rm -rf build", AccessLevel.MEDIUM)
        message = str(refused.value)
        assert message.startswith(terminal_linux.APPROVAL_MARK)
        request_id = message.split("[", 1)[1].split("]", 1)[0]
        approvals.decide(request_id, True)
        check_command("rm -rf build", AccessLevel.MEDIUM)  # now allowed, once
        with pytest.raises(TerminalError):
            check_command("rm -rf build", AccessLevel.MEDIUM)
    finally:
        approvals.interactive.reset(token)


def test_no_approval_cards_on_a_heartbeat():
    before = len(approvals.pending())
    with pytest.raises(TerminalError, match="only be given while they're chatting"):
        check_command("git reset --hard", AccessLevel.MEDIUM)
    assert len(approvals.pending()) == before


def test_critical_commands_still_refused_everywhere():
    with pytest.raises(TerminalError, match="every access level"):
        check_command("rm -rf /", AccessLevel.UNRESTRICTED)


# ---- messaging and asking ----

def test_send_ntfy_alias_respects_quiet_hours(monkeypatch):
    monkeypatch.setattr(message_tool, "quiet_now", lambda: True)
    assert message_tool.FUNCTIONS["send_ntfy"]("hello").startswith("Not sent")
    assert "send_ntfy" not in {s["function"]["name"] for s in message_tool.SCHEMAS}


def test_clean_options():
    assert ask_tool.clean_options(["A", " a ", "B", "", "C"]) == ["A", "B", "C"]
    assert ask_tool.clean_options("x | y") == ["x", "y"]
    assert len(ask_tool.clean_options([str(n) for n in range(10)])) == ask_tool.MAX_OPTIONS


def test_full_screen_programs_are_recognised_when_started():
    starts = terminal_linux._starts_tui
    assert starts("claude") == "claude"
    assert starts("cd ~/code/wise && claude --continue") == "claude"
    assert starts("/home/u/.local/bin/claude") == "claude"
    assert starts("npm run build") is None and starts("echo claude") is None


def test_send_keys_takes_a_few_named_keys_only(monkeypatch):
    monkeypatch.setattr(terminal_linux, "ACCESS_LEVEL", AccessLevel.MEDIUM)
    send = terminal_linux.terminal_send_keys
    assert "not a key name" in send(key="Escape; rm -rf /", name="nope")
    assert "not a key name" in send(key=" ".join(["Up"] * 9), name="nope")
    assert "give text to type or a key" in send(name="nope")


def test_claude_code_playbook_ships():
    from amadeus_amth import skills
    text = (skills.SEED_DIR / "claude-code" / "SKILL.md").read_text()
    assert "name: claude-code" in text and "Escape Escape" in text
