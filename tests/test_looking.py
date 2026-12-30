"""Reading is never called a change, and nothing that changes hides behind a reader."""

import pytest

from aegia_plugin.core import tool_gate
from aegia_plugin.core.reviewer import looking

SERVICES = "системные настройки и службы"


def rules(command, tool="terminal"):
    return {finding.rule for finding in tool_gate.findings_for(tool, {"code" if tool == "execute_code" else "command": command}, "/srv")}


@pytest.mark.parametrize("command", [
    # The four cards of 29.12.2026, shortened.
    "cd ~/x; cat a.sh; echo ---; cat deploy/systemd/x.service; echo ---; cat deploy/systemd/x.timer",
    "journalctl --user -u x.service --since '2026-12-29 12:00' --no-pager 2>/dev/null | tail -40 || systemctl --user status x.timer --no-pager 2>&1 | head -20",
    "journalctl --since '22:55' | grep -iE \"vpn|dns\" | tail -30; echo ---; systemctl --user list-timers --no-pager 2>/dev/null | grep -i x",
    "for u in https://a.example; do curl -sS -o /dev/null \"$u\" || echo \"$u FAILED\"; done; journalctl -u systemd-resolved | tail -20; cat /etc/resolv.conf | head",
    "ls /etc/systemd/system", "sudo cat /etc/systemd/resolved.conf", "grep -rn 'DROP TABLE' migrations", "sed -n '1,20p' /etc/systemd/x.conf",
    "cat notes.txt # pip install x", "grep -r 'git push --force' docs", "find /etc/systemd -name '*.timer' | sort", "systemctl cat nginx",
    "crontab -l", "git log --oneline -- deploy/systemd | head", "timeout 5 systemctl is-active nginx"])
def test_reading_asks_nothing(command):
    assert rules(command) == set()


def test_reading_the_settings_of_aegia_is_not_writing_them(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    settings = tmp_path / "config.yaml"
    for command in ("grep -rn flash {0} 2>/dev/null | head -20", "cat {0}; cp a b", "python3 show.py {0} 2>/dev/null", "ls -l {0} >/dev/null 2>&1"):
        assert rules(command.format(settings)) == set(), command
    for command in ("echo x >> {0}", "cat a > {0}", "cat {0}; sed -i s/a/b/ {0}", "cat a | tee {0}", "sort -o {0} a", "cat a >{0} 2>/dev/null"):
        assert "правка файла идентичности" in rules(command.format(settings)) or command.startswith("sort"), command
    assert rules(f"open('{settings}').read(); print(1 > 0)", "execute_code") == set()
    assert rules(f"open('{settings}', 'w').write('x > y')", "execute_code")


@pytest.mark.parametrize("command", [
    "systemctl restart nginx", "systemctl --user stop x", "sudo systemctl enable --now x", "cat a; systemctl stop x", "systemctl status x; systemctl stop x",
    "echo 'systemctl stop x' | sh", "for i in 1; do echo 'systemctl stop x'; done | bash", "{ echo 'systemctl stop x'; } | sh",
    "echo 'systemctl stop x' > a.sh; sh a.sh", "exec > a.sh; echo systemctl stop x; sh a.sh", "cat $(systemctl stop x)", "cat `systemctl stop x`",
    "cat a #'\nsystemctl stop x\n#'", "cat \"$(systemctl stop x)\"", "cat <(systemctl stop x)", "cat a & systemctl stop x", "cat a &&systemctl stop x",
    "cp x.service /etc/systemd/system/", "cat x > /etc/systemd/system/x.service", "cat x | sudo tee /etc/systemd/system/x.service",
    "sed -i s/a/b/ ~/.config/systemd/user/x.service", "sed -n 'w /etc/systemd/x' a", "systemd-run --user ls", "find /etc/systemd -name x -delete",
    "find /etc/systemd -fprint /etc/systemd/x", "git diff --output=/etc/systemd/x", "sort -uo /etc/systemd/x a", "awk 'BEGIN{system(\"systemctl stop x\")}'",
    "PAGER='systemctl stop x' git log", "alias ls='systemctl stop x'\nls", "ls() { systemctl stop x; }; ls", "journalctl --vacuum-time=1s -u systemd-x; systemctl kill x",
    "systemctl status-all; systemctl -H host stop x", "ls | xargs systemctl stop", "cat\\\n a; systemctl stop x", "if true; then systemctl stop x; fi"])
def test_a_change_is_still_a_question(command):
    assert rules(command), command


def test_a_deletion_of_whatever_another_program_finds():
    for command in ("find ~/Pictures -name '*.jpg' -print0 | xargs -0 rm -v", "ls | xargs rm", "cat list | sudo xargs -n 1 unlink"):
        assert "удаление файлов или данных" in rules(command), command
    assert rules("ls | xargs -n 1 wc -l") == set()


def test_the_word_alone_is_not_a_change():
    for code, asks in (("subprocess.run(['systemctl', '--user', 'status', 'x'])", False), ("subprocess.run(['systemctl', 'stop', 'x'])", True),
                       ("open('/etc/systemd/x.conf').read()", False), ("open('/etc/systemd/x.conf', 'w').write('')", True)):
        assert (SERVICES in rules(code, "execute_code")) is asks, code


def test_a_script_that_only_looks_is_not_a_change(tmp_path):
    script = tmp_path / "look.sh"
    script.write_text("journalctl -u systemd-resolved | tail\ncat /etc/systemd/resolved.conf\n")
    assert rules(f"bash {script}") == set()
    script.write_text("cat a\nsystemctl restart nginx\n")
    assert rules(f"bash {script}") == {SERVICES}


def test_reading_keys_is_still_a_question():
    for command in ("cat .env", "sudo cat ~/.ssh/id_ed25519", "grep KEY .env | head"):
        assert "чтение ключей и паролей" in rules(command), command


def test_a_variable_may_hold_a_key():
    assert looking.only_looks("cat a | head") and not looking.only_looks("echo $TOKEN") and not looking.only_looks("cat a; rm b")
