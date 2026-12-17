#!/usr/bin/env python3
"""Create a two-commit, non-networked example repository."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

def main():
    p = argparse.ArgumentParser()
    p.add_argument("directory",type=Path)
    a=p.parse_args()
    repo=a.directory.resolve()
    repo.mkdir(parents=True,exist_ok=False)
    def git(*args):
        return subprocess.check_output(["git","-C",str(repo),*args],text=True).strip()
    git("init","-q")
    git("config","user.name","Replay Fixture")
    git("config","user.email","fixture@example.invalid")
    git("config","commit.gpgsign","false")
    root=Path(__file__).resolve().parents[1]
    shutil.copyfile(root/"requirements.lock",repo/"requirements.lock")
    module=repo/"src/demo/__init__.py"
    module.parent.mkdir(parents=True)
    suite=repo/"tests/test_discount.py"
    suite.parent.mkdir()
    control="from demo import discount\n\ndef test_large_order():\n    assert discount(100) == 10\n"
    module.write_text("def discount(price):\n    return 10 if price >= 100 else -1\n")
    suite.write_text(control)
    git("add","."); git("commit","-qm","Fixture: original behavior")
    base=git("rev-parse","HEAD")
    module.write_text("def discount(price):\n    return 10 if price >= 100 else 0\n")
    suite.write_text(control+"\ndef test_small_order():\n    assert discount(9) == 0\n")
    git("add","."); git("commit","-qm","Fixture: fix and regression test")
    head=git("rev-parse","HEAD")
    print(json.dumps({"base":base,"head":head}))

if __name__=="__main__":
    main()
