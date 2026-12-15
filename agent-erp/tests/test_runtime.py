"""Restart a stopped local ERP without trusting an obsolete process record."""
import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import httpx
import pytest

SPEC=importlib.util.spec_from_file_location('local_erp_runtime',Path(__file__).resolve().parents[1]/'scripts/runtime.py')
runtime=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)

@pytest.fixture
def stale_runtime(tmp_path,monkeypatch):
    root=tmp_path/'erp';(root/'var').mkdir(parents=True)
    state=root/'var/process.json';state.write_text(json.dumps({'pid':24488}),'utf8')
    monkeypatch.setattr(runtime,'ROOT',root)
    monkeypatch.setattr(runtime,'STATE',state)
    monkeypatch.setattr(runtime.sys,'argv',['runtime.py','start'])
    monkeypatch.setattr(runtime.subprocess,'check_output',Mock(side_effect=subprocess.CalledProcessError(44135,['wmic.exe'])))
    return state

def healthy_response():
    return httpx.Response(200,json={'status':'ok','system':'OWN_ERP'},request=httpx.Request('GET','http://127.0.0.1:8020/healthz'))

def test_start_recovers_after_recorded_process_has_exited(stale_runtime,monkeypatch,capsys):
    child=SimpleNamespace(pid=13532,poll=lambda:None)
    launch=Mock(return_value=child)
    monkeypatch.setattr(runtime.subprocess,'Popen',launch)
    monkeypatch.setattr(runtime.httpx,'get',Mock(side_effect=[httpx.ConnectError('not running'),healthy_response(),healthy_response()]))
    runtime.main()
    assert launch.call_count==1
    assert json.loads(stale_runtime.read_text('utf8'))=={'pid':13532}
    assert json.loads(capsys.readouterr().out)['running'] is True
    assert '8020' in launch.call_args.args[0]

def test_start_does_not_replace_an_occupied_port_with_stale_record(stale_runtime,monkeypatch):
    launch=Mock()
    monkeypatch.setattr(runtime.subprocess,'Popen',launch)
    monkeypatch.setattr(runtime.httpx,'get',Mock(return_value=healthy_response()))
    with pytest.raises(SystemExit,match='PORT_8020_ALREADY_IN_USE'):
        runtime.main()
    launch.assert_not_called()
    assert json.loads(stale_runtime.read_text('utf8'))=={'pid':24488}
