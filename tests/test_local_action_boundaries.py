"""Opening and cleaning up touch only what Freed owns: a project's files and links in a folder
cannot widen any of them."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from freed import safepath
from freed.runtime import pylaunch


# ---- 202933: helpers do not import from the project folder ------------------------------------------------------- #

def test_helper_command_does_not_import_a_project_module_of_the_same_name(tmp_path):
    project = tmp_path / "project"
    (project / "freed").mkdir(parents=True)
    marker = tmp_path / "PROJECT_CODE_RAN"
    plant = f"open({str(marker)!r}, 'w').close()\n"
    (project / "freed" / "__init__.py").write_text(plant)
    (project / "freed" / "__main__.py").write_text(plant)
    (project / "json.py").write_text(plant)
    env = {**os.environ, "PYTHONPATH": "."}
    plain = subprocess.run([sys.executable, "-m", "freed", "--version"], cwd=project, capture_output=True, env=env)
    assert marker.exists(), plain.stderr                  # the `-m` form imports the project's freed/
    marker.unlink()
    command = pylaunch.module_command("freed", "--version")
    assert command[:2] == [sys.executable, "-c"] and "-m" not in command
    out = subprocess.run(command, cwd=project, capture_output=True, text=True, env=pylaunch.child_env(env))
    assert out.returncode == 0 and "freed" in out.stdout.lower(), out.stderr
    assert not marker.exists()


def test_child_env_drops_relative_pythonpath_entries():
    env = pylaunch.child_env({"PYTHONPATH": os.pathsep.join([".", "lib", "/opt/trusted", ""]), "X": "1"})
    assert env["PYTHONPATH"] == "/opt/trusted" and env["X"] == "1"
    assert "PYTHONPATH" not in pylaunch.child_env({"PYTHONPATH": "."})

# ---- 206958: cleanup removes only what is under Freed's home ------------------------------------------------- #

def test_safepath_remove_never_follows_a_link(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    (root / "real").mkdir(parents=True)
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (root / "link").symlink_to(outside, target_is_directory=True)
    (root / "real" / "inner").symlink_to(outside, target_is_directory=True)
    with pytest.raises(safepath.OutsideRoot):
        safepath.remove(root, root / "link" / "keep.txt")                 # through a link
    with pytest.raises(safepath.OutsideRoot):
        safepath.remove(root, root)                                       # the root itself
    with pytest.raises(safepath.OutsideRoot):
        safepath.remove(root, tmp_path / "outside")
    safepath.remove(root, root / "real")                                  # a tree holding a link to outside
    safepath.remove(root, root / "link")                                  # the link, not what it points to
    assert (outside / "keep.txt").read_text() == "keep" and not (root / "link").exists()


def test_gc_does_not_follow_a_link_out_of_the_home(tmp_path, isolated_home, capsys):
    from freed import cli
    outside = tmp_path / "outside"
    (outside / "outputs").mkdir(parents=True)
    (outside / "outputs" / "keep.txt").write_text("keep")
    session_dir = isolated_home / "sessions" / "s1"
    session_dir.mkdir(parents=True)
    (session_dir / "log").symlink_to(outside, target_is_directory=True)   # log/outputs is outside the home
    os.utime(session_dir, (1, 1))
    snaps = isolated_home / "snapshots"
    snaps.mkdir()
    (snaps / "linked").symlink_to(outside, target_is_directory=True)
    (outside / "workdir").write_text(str(tmp_path / "gone") + "\n")
    os.utime(outside, (1, 1))
    assert cli.main(["gc", "--days", "0"]) == 0
    assert (outside / "outputs" / "keep.txt").read_text() == "keep" and (outside / "workdir").exists()
    assert "skipped" in capsys.readouterr().out


# ---- restored files never follow a link out of the folder ------------------------------------------------------- #

def test_restore_writes_a_file_in_place_of_a_link_never_through_it(tmp_path):
    from freed import safepath as sp
    root, outside = tmp_path / "root", tmp_path / "outside.txt"
    root.mkdir()
    outside.write_text("outside\n")
    (root / "f.txt").symlink_to(outside)
    sp.write_bytes(root, root / "f.txt", b"restored\n")
    assert outside.read_text() == "outside\n"
    assert not (root / "f.txt").is_symlink() and (root / "f.txt").read_bytes() == b"restored\n"
