import contextlib
import io
import os
from pathlib import Path
import subprocess as sp
import sys
import sysconfig
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import replay
from judge import compare

def git(repo,*args):
    return sp.check_output(["git","-C",str(repo),*args],text=True).strip()

@pytest.fixture
def repo(tmp_path):
    path = tmp_path/"repo"; path.mkdir()
    git(path,"init","-q"); git(path,"config","user.email","fixture@example.invalid")
    git(path,"config","user.name","Fixture"); git(path,"config","commit.gpgsign","false")
    (path/"src/demo").mkdir(parents=True)
    (path/"tests").mkdir()
    (path/"requirements.lock").write_bytes((ROOT/"requirements.lock").read_bytes())
    return path

def save(repo, code, tests):
    (repo/"src/demo/__init__.py").write_text(code)
    (repo/"tests/test_app.py").write_text(tests)
    git(repo,"add","."); git(repo,"commit","--allow-empty","-qm","fixture")
    return git(repo,"rev-parse","HEAD")

def setup(repo, old, new, tests, oldtests="import demo\nimport pytest\ndef test_unchanged(): assert True\n"):
    base=save(repo,old,oldtests)
    head=save(repo,new,tests+"\n"+oldtests)
    from types import SimpleNamespace
    a=SimpleNamespace(repo=str(repo),base=base,head=head,source_root="src",package=["demo"],
                      helper=[],lock="requirements.lock",timeout=15,test_python=sys.executable)
    return a,replay.make_plan(a)

@pytest.mark.parametrize(("expression","before","after","expected"),[
    ("assert demo.value == 'head'","value='base'","value='head'","PROVEN (test only)"),
    ("assert demo.value == 1","value=1","value=1","NOT PROVEN"),
    ("assert demo.value == 1","value=0","value=2","STILL FAILING"),
    ("assert demo.new() == 1","value=0","def new(): return 1","INCONCLUSIVE"),
    ("assert demo.f(new_arg=1) == 1","def f(): return 0","def f(new_arg): return new_arg","INCONCLUSIVE"),
    ("assert eval(demo.expr) == 1","expr='undefined_name'","expr='1'","INCONCLUSIVE"),
    ("pytest.skip('skip')","value=0","value=1","INCONCLUSIVE"),
])
def test_verdict(repo, expression, before, after, expected):
    a,plan=setup(repo,before,after,"def test_change():\n    "+expression)
    l=replay.run_side(a,plan,"before")
    r=replay.run_side(a,plan,"after")
    result,rows,errors=compare(plan,l,r)
    assert result==expected, (l,r,rows,errors)
    if "new()" in expression:
        output=replay.report(plan,l,r)
        assert "AMBIGUOUS API ERROR" in output and "AttributeError" in output
        assert "PROVEN (test only)" not in output
        print("\nATTRIBUTEERROR FIXTURE\n"+output)

def test_unchanged_test_does_not_count(repo):
    oldtests="import demo\ndef test_unchanged(): assert demo.value > 0\n"
    a,plan=setup(repo,"value=1","value=2","def test_regression():\n    import demo\n    assert demo.value == 2",oldtests)
    a1,b1=(replay.run_side(a,plan,s) for s in ("before","after"))
    result,rows,_=compare(plan,a1,b1)
    assert result=="PROVEN (test only)"
    assert [(x["id"].split("::")[1],x["changed"],x["verdict"]) for x in rows]==[
        ("test_regression",True,"PROVEN (test only)"),("test_unchanged",False,"NOT PROVEN")]

def test_missing_import(repo):
    a,p=setup(repo,"value=1","new=2","from demo import new\ndef test_new(): assert new == 2")
    b,c=(replay.run_side(a,p,s) for s in ("before","after"))
    result,_,problems=compare(p,b,c)
    assert result=="INCONCLUSIVE" and "ImportError" in str(problems)

def test_installed_package_never_wins(repo,tmp_path):
    # Install an actual wheel into an otherwise fresh venv with pytest.
    env=tmp_path/"poisoned"; sp.run([sys.executable,"-m","venv","--system-site-packages",str(env)],check=True)
    exe=env/("Scripts/python.exe" if os.name=="nt" else "bin/python")
    purelib=Path(sp.check_output([str(exe),"-c","import sysconfig; print(sysconfig.get_path('purelib'))"],text=True).strip())
    (purelib/"fixture-pytest.pth").write_text(sysconfig.get_path("purelib")+"\n")
    wheel=tmp_path/"demo-1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel,"w") as z:
        z.writestr("demo/__init__.py","value = 'INSTALLED_POISON'\n")
        z.writestr("demo-1.0.dist-info/METADATA","Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n")
        z.writestr("demo-1.0.dist-info/WHEEL","Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        z.writestr("demo-1.0.dist-info/RECORD","")
    sp.run([str(exe),"-m","pip","--disable-pip-version-check","install","--no-deps",str(wheel)],check=True,stdout=sp.DEVNULL)
    installed=sp.check_output([str(exe),"-c","import demo; print(demo.value)"],cwd=tmp_path,text=True).strip()
    assert installed=="INSTALLED_POISON"
    a,p=setup(repo,"value='BASE_SENTINEL'","value='HEAD_SENTINEL'",'''def test_origin():
    import demo
    from pathlib import Path
    assert Path(demo.__file__).resolve() == Path.cwd() / 'src/demo/__init__.py'
    assert demo.value == 'HEAD_SENTINEL', f'checkout value: {demo.value}'
''')
    a.test_python=str(exe)
    b,c=(replay.run_side(a,p,s) for s in ("before","after"))
    output=replay.report(p,b,c)
    assert compare(p,b,c)[0]=="PROVEN (test only)", output
    assert "BASE_SENTINEL" in output and "INSTALLED_POISON" not in output
    print(f"\nINSTALLED PACKAGE CONTROL: {installed} (outside checkout)\n"+output)

def test_provenance_guard_detects_installed_copy(repo):
    old = "value=1"
    new = "value=2"
    test = """def test_forged_origin():
    import demo
    demo.__file__ = '/outside/site-packages/demo/__init__.py'
    assert demo.value == 2
"""
    a,p=setup(repo,old,new,test)
    b,c=(replay.run_side(a,p,s) for s in ("before","after"))
    verdict,_,problems=compare(p,b,c)
    assert verdict=="INCONCLUSIVE" and "import provenance" in str(problems)

def test_missing_and_flaky_are_inconclusive():
    p=dict(base="a",head="b",files=["tests/test_x.py"],whole=[],changed=["tests/test_x.py::test_x"])
    def side(name, states):
        return dict(base="a",head="b",side=name,runs=[
            {"tests":{"tests/test_x.py::test_control":{"state":"pass"}, **({"tests/test_x.py::test_x":{"state":x,"exception_type":"AssertionError" if x=="failure" else ""}} if x else {})}} for x in states])
    for states in [("pass","failure","pass"),("pass",None,"pass")]:
        assert compare(p,side("before",states),side("after",["pass"]*3))[0]=="INCONCLUSIVE"

def test_no_test_changes(repo):
    base=save(repo,"value=1","def test_a(): assert True")
    head=save(repo,"value=2","def test_a(): assert True")
    from types import SimpleNamespace
    p=replay.make_plan(SimpleNamespace(repo=repo,base=base,head=head,source_root="src",package=["demo"],helper=[],lock="requirements.lock",timeout=15))
    assert compare(p,None,None)[0]=="NO TESTS TO VERIFY"

def test_timeout(repo):
    a,p=setup(repo,"value=1","value=2",'''def test_slow():
    import demo
    import time
    time.sleep(10)
''')
    a.timeout=1
    p["timeout"]=1
    b=replay.run_side(a,p,"before")
    verdict,_,problems=compare(p,b,None)
    assert verdict=="INCONCLUSIVE" and "timed out" in str(problems)

def test_changed_failure_blocks_overall():
    p=dict(base="a",head="b",files=["tests/test_x.py"],whole=[],
           changed=["tests/test_x.py::test_fix","tests/test_x.py::test_other"])
    def report(side,good,bad):
        return dict(base="a",head="b",side=side,runs=[{"tests":{
            "tests/test_x.py::test_fix":{"state":good,"exception_type":"AssertionError" if good=="failure" else ""},
            "tests/test_x.py::test_other":{"state":bad,"exception_type":{"failure":"AssertionError","api-error":"TypeError"}.get(bad,"")},
            "tests/test_x.py::test_unchanged":{"state":"pass"},
        }}]*3)
    before=report("before","failure","pass")
    assert compare(p,before,report("after","pass","failure"))[0]=="STILL FAILING"
    assert compare(p,before,report("after","pass","api-error"))[0]=="INCONCLUSIVE"

def test_helper_overlay_not_source(repo):
    helper=repo/"tests/helper_data.json"
    helper.write_text('{"expected": 7}')
    base=save(repo,"value=1","def test_old(): assert True")
    helper.write_text('{"expected": 2}')
    test='''import demo
from pathlib import Path
import json

def test_new():
    assert demo.value == json.loads(Path('tests/helper_data.json').read_text())['expected']
'''
    head=save(repo,"value=2",test)
    from types import SimpleNamespace
    a=SimpleNamespace(repo=repo,base=base,head=head,source_root="src",package=["demo"],
                      helper=["tests/helper_data.json"],lock="requirements.lock",timeout=15,test_python=sys.executable)
    p=replay.make_plan(a)
    assert p["helpers"]==[["tests/helper_data.json","M"]]
    reports=[replay.run_side(a,p,side) for side in ("before","after")]
    assert compare(p,*reports)[0]=="PROVEN (test only)"
    a.helper=[]
    assert "not comparable" in replay.make_plan(a)["problem"]

@pytest.mark.parametrize("old,new,body,exception,verdict", [
    ("data={}", "data={'x':1}", "assert demo.data['x'] == 1", "KeyError", "PROVEN (test only)"),
    ("value='wrong'", "value='1'", "assert int(demo.value) == 1", "ValueError", "PROVEN (test only)"),
    ("value=0", "value=2", "assert 2/demo.value == 1", "ZeroDivisionError", "PROVEN (test only)"),
    ("def f(): return 0", "def f(): raise ValueError('expected')",
     "with pytest.raises(ValueError):\n        demo.f()", "Failed", "PROVEN (test only)"),
    ("def f(): raise ImportError('old API')", "def f(): return 1",
     "assert demo.f() == 1", "ImportError", "INCONCLUSIVE"),
    ("def f(): return {}['x']", "def f(): return int('bad')",
     "assert demo.f() == 1", "KeyError", "STILL FAILING"),
])
def test_body_exception_evidence(repo, old, new, body, exception, verdict):
    a,p=setup(repo,old,new,"def test_regression():\n    "+body)
    reports=[replay.run_side(a,p,side) for side in ("before","after")]
    actual, rows, problems=compare(p,*reports)
    assert not problems
    row=next(row for row in rows if row["id"].endswith("::test_regression"))
    assert actual==row["verdict"]==verdict
    assert row["before_types"]==[exception]
    rendered=replay.report(p,*reports)
    assert f"exception (before): {exception}" in rendered
    if exception=="Failed":
        assert "DID NOT RAISE" in rendered
    if verdict=="STILL FAILING":
        assert row["after_types"]==["ValueError"]
    print(f"BODY FIXTURE: {exception} -> {actual}")

def test_setup_error_is_not_evidence(repo):
    a,p=setup(repo,"value=0","value=1",'''import demo
import pytest

@pytest.fixture
def setup_value():
    if demo.value == 0:
        raise KeyError('setup only')
    return demo.value

def test_regression(setup_value):
    assert setup_value == 1
''')
    reports=[replay.run_side(a,p,x) for x in ("before","after")]
    result,_,problems=compare(p,*reports)
    assert result=="INCONCLUSIVE"
    assert "setup:" in str(problems) and "KeyError" in str(problems)

def test_hasattr_is_a_false_positive_for_behavioral_proof(repo):
    a,p=setup(repo,"value=1","def new(): pass","def test_existence(): assert hasattr(demo, 'new')")
    reports=[replay.run_side(a,p,side) for side in ("before","after")]
    assert compare(p,*reports)[0]=="PROVEN (test only)"

def test_different_failure_types_are_not_repeatable():
    p=dict(base="a",head="b",files=["tests/test_x.py"],whole=[],changed=["tests/test_x.py::test_x"])
    def side(label, observations):
        return dict(base="a",head="b",side=label,
                    runs=[{"tests":{"tests/test_x.py::test_x":{"state":state,"exception_type":kind}}}
                          for state,kind in observations])
    a=side("before",[("failure","KeyError"),("failure","ValueError"),("failure","KeyError")])
    b=side("after",[("pass","")]*3)
    assert compare(p,a,b)[0]=="INCONCLUSIVE"

def test_editable_install_from_other_checkout(repo,tmp_path):
    # Use pip's real PEP 660 editable-install path with a dependency-free,
    # fixture-only backend so the test can run without network or setuptools.
    alien=tmp_path/"other-checkout"
    (alien/"src/demo").mkdir(parents=True)
    (alien/"src/demo/__init__.py").write_text("value = 'EDITABLE_POISON'\n")
    (alien/"pyproject.toml").write_text('[build-system]\nrequires=[]\nbuild-backend="backend"\nbackend-path=["."]\n')
    (alien/"backend.py").write_text("""from pathlib import Path
from zipfile import ZipFile

def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    name='demo-1.0-py3-none-any.whl'
    with ZipFile(Path(wheel_directory) / name,'w') as z:
        z.writestr('_demo_editable.pth', str(Path(__file__).parent / 'src') + chr(10))
        z.writestr('demo-1.0.dist-info/METADATA', 'Metadata-Version: 2.1\\nName: demo\\nVersion: 1.0\\n')
        z.writestr('demo-1.0.dist-info/WHEEL', 'Wheel-Version: 1.0\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n')
        z.writestr('demo-1.0.dist-info/RECORD', '')
    return name
""")
    git(alien,"init","-q")
    git(alien,"add",".")
    git(alien,"-c","user.name=Test","-c","user.email=fixture@example.invalid","commit","-qm","Other checkout")
    env=tmp_path/"editable-env"
    sp.run([sys.executable,"-m","venv",str(env)],check=True)
    exe=env/("Scripts/python.exe" if os.name=="nt" else "bin/python")
    purelib=Path(sp.check_output([str(exe),"-c","import sysconfig; print(sysconfig.get_path('purelib'))"],text=True).strip())
    (purelib/"fixture-pytest.pth").write_text(sysconfig.get_path("purelib")+"\n")
    sp.run([str(exe),"-m","pip","--disable-pip-version-check","install","--no-build-isolation","--no-index","--no-deps",
            "-e",str(alien)],check=True,stdout=sp.DEVNULL)
    installed=sp.check_output([str(exe),"-c",
        "import demo,json,importlib.metadata as m; print(demo.value); print(json.loads(m.distribution('demo').read_text('direct_url.json'))['dir_info']['editable']); print(demo.__file__)"],
        cwd=tmp_path,text=True).splitlines()
    assert installed[:2]==["EDITABLE_POISON","True"]
    assert Path(installed[2]).resolve()==(alien/"src/demo/__init__.py").resolve()
    a,p=setup(repo,"value='BASE_SENTINEL'","value='HEAD_SENTINEL'",'''def test_origin():
    from pathlib import Path
    assert Path(demo.__file__).resolve() == Path.cwd() / 'src/demo/__init__.py'
    assert demo.value == 'HEAD_SENTINEL', f'checkout value: {demo.value}'
''')
    a.test_python=str(exe)
    reports=[replay.run_side(a,p,side) for side in ("before","after")]
    output=replay.report(p,*reports)
    assert compare(p,*reports)[0]=="PROVEN (test only)", output
    assert "BASE_SENTINEL" in output and "EDITABLE_POISON" not in output
    print("\nEDITABLE CONTROL: EDITABLE_POISON (pip editable install from another checkout)\n"+output)
