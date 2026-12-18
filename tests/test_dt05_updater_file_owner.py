"""DT05 (s12, live on Linux): after an update every file the updater had put in the install folder belonged to root, and the
user's own setup.sh stopped with «.env: Permission denied». The files the updater replaces (BUNDLE_FILES, BUNDLE_DIRS,
.env) now get the install folder's owner after an update, after both kinds of rollback, and once when the updater starts.

The tests do not run as root, so ownership is simulated per inode: a file nobody has chowned is root's (what the updater
creates), the install folder is USER's, and chown/lchown only record. Docker is never called."""

import importlib.util
import logging
import os
import stat
from pathlib import Path

import pytest

UPDATER_PATH = Path(__file__).resolve().parent.parent / "services" / "updater" / "updater.py"
USER, GROUP = 4242, 4343
USER_PATHS = ("configs", "state", "data", "logs", "models", "docker-compose.override.yml")


def _bundle(root: Path, version: str) -> Path:
    (root / "docker" / "searxng").mkdir(parents=True)
    for name in ("docker-compose.yml", "docker-compose.gpu.yml", ".env.example", "setup.sh", "setup.ps1"):
        (root / name).write_text(f"# {version}\n")
    (root / "setup.sh").chmod(0o755)
    (root / "VERSION").write_text(f"{version}\n")
    (root / "docker" / "Caddyfile").write_text(f"# {version}\n")
    (root / "docker" / "searxng" / "settings.yml").write_text(f"# {version}\n")
    return root


class Owners:
    """Simulated owners: {inode: (uid, gid)}; unknown inodes are root's, the install folder is `home_owner`'s."""

    def __init__(self, home: Path, monkeypatch):
        self.home, self.home_owner = home, (USER, GROUP)
        self.by_inode, self.touched, self.fail = {}, [], False
        self._lstat, stat_ = os.lstat, os.stat

        def fake(real):
            def call(path, *a, **kw):
                return self._with_owner(real(path, *a, **kw), path)
            return call

        def chown(path, uid, gid, **kw):
            self.touched.append(str(path))
            if self.fail:
                raise PermissionError(1, "Operation not permitted", str(path))
            follow = kw.get("follow_symlinks", True)
            self.by_inode[(stat_ if follow else self._lstat)(path).st_ino] = (uid, gid)

        monkeypatch.setattr(os, "stat", fake(os.stat))
        monkeypatch.setattr(os, "lstat", fake(os.lstat))
        monkeypatch.setattr(os, "chown", chown)
        monkeypatch.setattr(os, "lchown", lambda p, u, g: chown(p, u, g, follow_symlinks=False))

    def _with_owner(self, st, path):
        fields, extra = st.__reduce__()[1]
        fields = list(fields)
        is_home = isinstance(path, str | os.PathLike) and Path(path) == self.home
        fields[4], fields[5] = self.home_owner if is_home else self.by_inode.get(st.st_ino, (0, 0))
        return os.stat_result(tuple(fields), extra)

    def of(self, path: Path) -> tuple[int, int]:
        return self.by_inode.get(self._lstat(path).st_ino, (0, 0))


@pytest.fixture
def box(tmp_path, monkeypatch):
    home = _bundle(tmp_path / "ktsb", "v1.11.1")
    for d in ("configs", "state/updater", "data", "logs", "models"):
        (home / d).mkdir(parents=True)
        (home / d / "keep.txt").write_text("the user's\n")
    (home / "configs" / "service_token.env").write_text("KAARE_SERVICE_TOKEN=t\n")
    (home / "docker-compose.override.yml").write_text("# the user's\n")
    (home / ".env").write_text("KTSB_VERSION=v1.11.1\n")
    (home / ".env").chmod(0o640)
    monkeypatch.setenv("KTSB_HOME", str(home))
    spec = importlib.util.spec_from_file_location("ktsb_updater_file_owner", UPDATER_PATH)
    upd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(upd)
    staged = _bundle(tmp_path / "staged", "v1.12.0")
    monkeypatch.setattr(upd, "SOCK_PATH", home / "state" / "updater" / "updater.sock")
    monkeypatch.setattr(upd, "preflight", lambda v: {"version": v})
    monkeypatch.setattr(upd, "download_and_stage", lambda rel: staged)
    monkeypatch.setattr(upd, "compose", lambda *a, **k: "")
    monkeypatch.setattr(upd, "health", lambda v: None)
    monkeypatch.setattr(upd, "self_update_if_needed", lambda v: None)
    monkeypatch.setattr(upd, "repair_temp_named", lambda: None)
    return upd, home, Owners(home, monkeypatch)


def _shipped(home: Path) -> list[Path]:
    names = ("docker-compose.yml", "docker-compose.gpu.yml", ".env.example", "setup.sh", "setup.ps1", "VERSION", ".env")
    return [home / n for n in names] + [home / "docker", *(home / "docker").rglob("*")]


def _not_the_user_s(home: Path, owners: Owners) -> list[str]:
    return [str(p.relative_to(home)) for p in _shipped(home) if owners.of(p) != (USER, GROUP)]


def _modes(home: Path) -> dict:
    return {str(p.relative_to(home)): stat.S_IMODE(p.stat().st_mode) for p in _shipped(home)}


def _user_paths_touched(home: Path, owners: Owners) -> list[str]:
    roots = [str(home / n) for n in USER_PATHS]
    return [t for t in owners.touched if any(t == r or t.startswith(r + "/") for r in roots)]


# ── 1. after an update, an automatic rollback and «Go back» ───────────────────


def test_after_an_update_the_files_belong_to_the_install_folder_s_owner(box):
    upd, home, owners = box
    upd.do_update("v1.12.0")
    assert upd.read_state()["result"] == "updated" and upd.current_version() == "v1.12.0"
    assert _not_the_user_s(home, owners) == []
    assert _user_paths_touched(home, owners) == []


def test_the_owner_is_right_before_the_images_are_pulled(box, monkeypatch):
    """The pull can take an hour; setup.sh must not be locked out meanwhile."""
    upd, home, owners = box
    seen = []
    monkeypatch.setattr(upd, "compose", lambda *a, **k: seen.append(_not_the_user_s(home, owners)) or "")
    upd.do_update("v1.12.0")
    assert seen and seen[0] == []


def test_after_an_automatic_rollback(box, monkeypatch):
    upd, home, owners = box

    def pull_fails(*args, **kw):
        if args[0] == "pull":
            raise upd.UpdateError("no network")
        return ""

    monkeypatch.setattr(upd, "compose", pull_fails)
    upd.do_update("v1.12.0")
    assert upd.read_state()["result"] == "rolled_back" and upd.current_version() == "v1.11.1"
    assert _not_the_user_s(home, owners) == []
    assert _user_paths_touched(home, owners) == []


def test_after_go_back(box):
    upd, home, owners = box
    upd.do_update("v1.12.0")
    owners.by_inode.clear()
    upd.do_manual_rollback()
    assert upd.read_state()["result"] == "rolled_back" and upd.current_version() == "v1.11.1"
    assert _not_the_user_s(home, owners) == []
    assert _user_paths_touched(home, owners) == []


# ── 2. repaired once when the updater starts ──────────────────────────────────


def test_a_start_after_an_update_by_an_older_updater_repairs_the_files(box):
    upd, home, owners = box
    upd.write_state(phase="self_update")
    modes = _modes(home)
    upd.resume_after_restart()
    assert _not_the_user_s(home, owners) == []
    assert _user_paths_touched(home, owners) == []
    assert _modes(home) == modes
    owners.touched.clear()
    upd.resume_after_restart()
    assert owners.touched == []  # nothing left to repair


def test_a_start_only_repairs_what_root_owns(box):
    upd, home, owners = box
    other = home / "setup.ps1"
    owners.by_inode[other.stat().st_ino] = (777, 777)
    upd.resume_after_restart()
    assert owners.of(other) == (777, 777)
    assert owners.of(home / ".env") == (USER, GROUP)


# ── 3. symlinks and modes ─────────────────────────────────────────────────────


def test_symlinks_are_not_followed(box, tmp_path):
    upd, home, owners = box
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "sub" / "secret").write_text("x")
    (home / "setup.ps1").unlink()
    (home / "setup.ps1").symlink_to(outside / "sub" / "secret")
    (home / "docker" / "link").symlink_to(outside / "sub")
    (home / "docker" / "to-configs").symlink_to(home / "configs")
    upd.resume_after_restart()
    assert owners.of(home / ".env") == (USER, GROUP)  # the repair did run
    for p in (outside, outside / "sub", outside / "sub" / "secret", home / "configs", home / "configs" / "keep.txt"):
        assert owners.of(p) == (0, 0), p
    assert owners.of(home / "setup.ps1") == owners.of(home / "docker" / "link") == (0, 0)  # nor the links themselves


def test_a_symlinked_docker_folder_is_left_alone(box, tmp_path):
    upd, home, owners = box
    (home / "docker").rename(tmp_path / "elsewhere")
    (home / "docker").symlink_to(tmp_path / "elsewhere")
    upd.resume_after_restart()
    assert owners.of(home / ".env") == (USER, GROUP)
    assert owners.of(tmp_path / "elsewhere") == (0, 0)
    assert owners.of(tmp_path / "elsewhere" / "Caddyfile") == (0, 0)


def test_modes_are_kept_through_update_and_go_back(box):
    upd, home, _ = box
    before = _modes(home)
    upd.do_update("v1.12.0")
    assert _modes(home) == before and before[".env"] == 0o640 and before["setup.sh"] == 0o755
    upd.do_manual_rollback()
    assert _modes(home) == before


# ── 4. a moved or copied install ──────────────────────────────────────────────


def test_nothing_is_changed_when_ktsb_home_is_another_folder(box, tmp_path, monkeypatch):
    upd, _, owners = box
    new = tmp_path / "ktsb-new" / "state" / "updater"
    new.mkdir(parents=True)
    monkeypatch.setattr(upd, "SOCK_PATH", new / "updater.sock")  # this updater belongs to the new folder
    upd.resume_after_restart()
    assert owners.touched == []


# ── 5. chown refused, and a folder that is root's ─────────────────────────────


def test_a_refused_chown_is_logged_once_and_the_update_goes_on(box, caplog):
    upd, _, owners = box
    owners.fail = True
    with caplog.at_level(logging.WARNING, logger="ktsb.updater"):
        upd.do_update("v1.12.0")
    assert upd.read_state()["result"] == "updated"
    assert len([r for r in caplog.records if "owner" in r.getMessage()]) == 1


def test_an_install_folder_owned_by_root_is_left_as_it_is(box):
    upd, home, owners = box
    owners.home_owner = (0, 0)
    owners.by_inode[(home / ".env").stat().st_ino] = (USER, GROUP)
    upd.resume_after_restart()
    assert owners.touched == []
    upd.do_update("v1.12.0")
    assert owners.of(home / ".env") == (USER, GROUP)  # set_env_value keeps it; it is not handed to root
    assert {Path(t).name for t in owners.touched} == {".env"}
