import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess as sp
import sys

import pytest

from test_replay import ROOT, git, repo, save
import replay

def scenario(repo):
    base = save(repo, "value=0", "import demo\ndef test_old(): assert True")
    head = save(repo, "value=1", "import demo\ndef test_old(): assert True\ndef test_fix(): assert demo.value == 1")
    return SimpleNamespace(repo=repo, base=base, head=head, source_root="src", package=["demo"],
                           helper=[], lock="requirements.lock", timeout=15, test_python=sys.executable)

def test_merge_base_remains_default(repo):
    a=scenario(repo)
    p=replay.make_plan(a)
    assert "problem" not in p and "external_bytes" not in p
    a.lock="missing.lock"
    assert "missing.lock" in replay.make_plan(a)["problem"]

def test_external_snapshotted_once_in_both_sides_and_reported(repo,tmp_path,monkeypatch):
    a=scenario(repo)
    closed=tmp_path/"Reviewer Lock.txt"
    raw=(ROOT/"requirements.lock").read_bytes()
    closed.write_bytes(raw)
    a.external_lockfile=str(closed)
    a.lock="not-in-the-merge-base.lock"
    p=replay.make_plan(a)
    assert "problem" not in p
    assert p["external_sha256"]==hashlib.sha256(raw).hexdigest()
    # Replace the original after planning. Observe the real scratch lock bytes
    # each time the probe is invoked, on both before and after.
    closed.write_text("malformed and different")
    real_run=sp.run
    seen=[]
    def observe(cmd,*args,**kwargs):
        if any(str(part).endswith("/probe.py") for part in cmd):
            seen.append((Path(kwargs["cwd"]).parent/"trusted.lock").read_bytes())
        return real_run(cmd,*args,**kwargs)
    monkeypatch.setattr(replay.sp,"run",observe)
    b,c=[replay.run_side(a,p,side) for side in ("before","after")]
    assert seen==[raw]*6
    text=replay.report(p,b,c)
    assert "Overall: PROVEN (test only)" in text
    assert "External lockfile used (not from the merge base). SHA-256: "+hashlib.sha256(raw).hexdigest() in text
    assert "--external-lockfile" in text and str(closed) in text

@pytest.mark.parametrize("position",["inside","alias-inside","alias-outside"])
def test_reject_path_in_checkout(repo,tmp_path,position):
    a=scenario(repo)
    outside,inside=tmp_path/"external.lock",repo/"inside.lock"
    raw=(ROOT/"requirements.lock").read_bytes()
    if position=="inside":
        inside.write_bytes(raw); a.external_lockfile=str(inside)
    elif position=="alias-inside":
        outside.write_bytes(raw); inside.symlink_to(outside); a.external_lockfile=str(inside)
    else:
        inside.write_bytes(raw); outside.symlink_to(inside); a.external_lockfile=str(outside)
    assert "must be outside" in replay.make_plan(a)["problem"]

@pytest.mark.parametrize("content",[
    "pytest==8.4.2\n", "pytest>=8 --hash=sha256:"+"a"*64, "-r other.lock\n",
    "pytest @ https://example.invalid/pytest.whl --hash=sha256:"+"a"*64,
    "# comment " + chr(92) + "\n--extra-index-url https://example.invalid\n",
])
def test_reject_unhashed_or_nonflat_lock(repo,tmp_path,content):
    a=scenario(repo); f=tmp_path/"external.lock"; f.write_text(content)
    a.external_lockfile=str(f)
    assert "problem" in replay.make_plan(a)

def test_cli_rejects_external_lock_in_nonlocal_modes(repo,tmp_path):
    a=scenario(repo)
    q=sp.run([sys.executable,str(ROOT/"replay.py"),"before","--repo",str(repo),"--base",a.base,
               "--head",a.head,"--package","demo","--external-lockfile",str(tmp_path/"external.lock")],
             text=True,capture_output=True)
    assert q.returncode==2 and "only supported in local mode" in q.stderr

def test_pip_rejects_incorrect_wheel_hash(repo,tmp_path):
    import zipfile

    a=scenario(repo)
    a.test_python=None   # Exercise real venv creation and pip, with no network.
    wheels=tmp_path/"wheelhouse"
    wheels.mkdir()
    f=wheels/"demolockfixture-1.0-py3-none-any.whl"
    with zipfile.ZipFile(f,"w") as z:
        z.writestr("demolockfixture-1.0.dist-info/METADATA","Metadata-Version: 2.1\nName: demolockfixture\nVersion: 1.0\n")
        z.writestr("demolockfixture-1.0.dist-info/WHEEL","Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        z.writestr("demolockfixture-1.0.dist-info/RECORD","")
    lock=tmp_path/"wrong-hash.lock"
    lock.write_text("demolockfixture==1.0 --hash=sha256:"+"0"*64+"\n")
    a.external_lockfile=str(lock)
    a.wheelhouse=str(wheels)
    p=replay.make_plan(a)
    assert "problem" not in p
    result=replay.run_side(a,p,"before")
    assert result["problem"]=="dependency install failed in run 1 (pip exit 1)"
