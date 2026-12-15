"""Connect the local Agent platform to this ERP and remove only teaching-derived local data."""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import dotenv_values, set_key
from sqlalchemy import func, select

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT.parent / 'commerce-ai-hub'
PYTHON = HUB / '.venv/Scripts/python.exe'
STATE = HUB / 'var/runtime/local-processes.json'
BASE = 'http://127.0.0.1:8020/lingxing-erp'
sys.path.insert(0, str(HUB / 'src'))


def commands():
    return {
        'api': [str(PYTHON), '-m', 'uvicorn', 'commerce_hub.entrypoints.api.app:create_app',
                '--factory', '--host', '127.0.0.1', '--port', '8015'],
        'worker': [str(HUB / '.venv/Scripts/hub.exe'), 'worker', 'analysis'],
    }


def owned(pid, name):
    result = subprocess.run(['wmic.exe', 'process', 'where', f'ProcessId={pid}', 'get',
                             'CommandLine', '/value'], capture_output=True, text=True, errors='replace')
    text = result.stdout.casefold()
    if 'commandline=' not in text:
        return False
    assert str(HUB).casefold() in text, 'UNRELATED_PROCESS_DENIED'
    assert ('--port 8015' if name == 'api' else 'worker analysis') in text, 'PROCESS_IDENTITY_CHANGED'
    return True


def stop():
    saved = json.loads(STATE.read_text('utf8')) if STATE.exists() else {}
    verified = [(name, pid) for name, pid in saved.items() if name in commands() and owned(pid, name)]
    for name, pid in verified:
        subprocess.run(['taskkill.exe', '/PID', str(pid), '/T', '/F'], check=True, capture_output=True)
    return [name for name, _ in verified]


def start():
    saved = json.loads(STATE.read_text('utf8')) if STATE.exists() else {}
    for name, args in commands().items():
        if saved.get(name) and owned(saved[name], name):
            continue
        with (HUB / f'var/runtime/{name}.log').open('ab') as log:
            child = subprocess.Popen(args, cwd=HUB, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS)
        saved[name] = child.pid
        STATE.write_text(json.dumps(saved), encoding='utf8')
        time.sleep(1)
        assert child.poll() is None, name.upper()+'_START_FAILED_CHECK_LOCAL_LOG'
    for _ in range(40):
        try:
            if httpx.get('http://127.0.0.1:8015/health/ready', timeout=2, trust_env=False).is_success:
                break
        except httpx.HTTPError:
            pass
        time.sleep(.5)
    else:
        raise RuntimeError('AGENT_API_HEALTH_TIMEOUT')
    return saved


def switch():
    os.chdir(HUB)
    from commerce_hub.bootstrap.settings import Settings
    from commerce_hub.infrastructure.mysql import Database, AnalysisRun, AgentTask
    settings = Settings()
    db = Database(settings)
    assert (db.engine.url.host, db.engine.url.port, db.engine.url.database) == ('127.0.0.1', 13308, 'commerce_hub_agents')
    with db.uow() as s:
        assert not s.scalar(select(func.count()).select_from(AnalysisRun).where(AnalysisRun.state.in_(['PENDING', 'RUNNING']))), 'ACTIVE_ANALYSIS'
        assert not s.scalar(select(func.count()).select_from(AgentTask).where(AgentTask.state == 'RUNNING')), 'ACTIVE_TASK'
    cfg = dotenv_values(ROOT / '.env')
    assert cfg['ERP_CONNECTION_ID'].startswith('OWN_ERP_')
    with httpx.Client(timeout=10, trust_env=False) as http:
        health = http.get(BASE+'/healthz'); health.raise_for_status()
        assert health.json()['connectionId'] == cfg['ERP_CONNECTION_ID']
        login = http.post(BASE+'/api/auth-server/oauth/access-token', json={
            'appId': cfg['ERP_ADMIN_USER'], 'appSecret': cfg['ERP_ADMIN_PASSWORD']})
        login.raise_for_status()
        me = http.get(BASE+'/api/v1/me', headers={'Authorization': 'Bearer '+login.json()['data']['access_token']})
        me.raise_for_status()
        assert me.json()['data']['connectionId'] == cfg['ERP_CONNECTION_ID']
    stopped = stop()
    update = {
        'ERP_CONNECTION_ID': cfg['ERP_CONNECTION_ID'], 'ERP_BASE_URL': BASE,
        'ERP_USERNAME': cfg['ERP_ADMIN_USER'], 'ERP_PASSWORD': cfg['ERP_ADMIN_PASSWORD'],
        'RP_ERP_APP_ID': cfg['ERP_ADMIN_USER'], 'RP_ERP_APP_SECRET': cfg['ERP_ADMIN_PASSWORD'],
        'ERP_CA_FILE': '', 'ERP_SOURCE_PROFILE_ID': '', 'ERP_SOURCE_TIMEZONE': 'Asia/Shanghai',
        'RP_ERP_AS_OF': datetime.now(timezone.utc).date().isoformat(), 'RP_ERP_SKUS': '',
        'OPERATIONS_SOURCE_MODE': 'erp-readonly', 'REPLENISHMENT_SOURCE_MODE': 'erp-readonly',
        'RP_ERP_WRITE_ENABLED': 'true', 'BUSINESS_FORMS_ERP_WRITE_ENABLED': 'true',
    }
    for key, value in update.items():
        set_key(HUB / '.env', key, value)
    profile = {
        'approvedBy': 'USER_2026-11-15', 'actorId': 'DEMO_A', 'tenantId': 'DEMO_TA',
        'environment': 'sandbox', 'sourceActorId': 1, 'sourceTenantId': 1,
        'connectionId': cfg['ERP_CONNECTION_ID'], 'mappingVersion': 'own-erp-empty-initial',
        'stores': [], 'businessTimezone': 'Asia/Shanghai', 'localTimezones': {},
        'tenantSharedSupply': {'approvedBy': 'USER_2026-11-15', 'sourceTenantId': 1, 'contributorStoreIds': []},
    }
    profile_path = HUB / 'var/erp-profiles/operations-stores.json'
    profile_path.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding='utf8')
    result = subprocess.run([str(PYTHON), str(ROOT / 'scripts/purge_agent_teaching_data.py'), '--apply'],
                            cwd=HUB, capture_output=True, text=True, encoding='utf8',
                            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    if result.returncode:
        raise RuntimeError('LOCAL_CLEANUP_FAILED: '+result.stderr[-2500:])
    cleanup = json.loads(result.stdout)
    processes = start()
    report = {'connectionId': cfg['ERP_CONNECTION_ID'], 'baseUrl': BASE, 'stopped': stopped,
        'processes': processes, 'teachingErpTouched': False, 'mappingRequired': True,
        'cleanup': cleanup, 'switchedAt': datetime.now(timezone.utc).isoformat()}
    target = ROOT / 'var/delivery/connection-switch.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('action', choices=['switch', 'start', 'stop'])
    args = parser.parse_args()
    if args.action == 'switch': switch()
    else: print(json.dumps({'action': args.action, 'result': start() if args.action == 'start' else stop()}))
