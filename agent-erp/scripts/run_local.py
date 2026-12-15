"""Keep ERP, Agent API and worker alive in one local foreground session."""
import json
import subprocess
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT.parent / 'commerce-ai-hub'
PYTHON = HUB / '.venv/Scripts/python.exe'


def main():
    for port in (8015, 8020):
        try:
            r = httpx.get(f'http://127.0.0.1:{port}/health/live' if port == 8015 else f'http://127.0.0.1:{port}/healthz',
                          timeout=2, trust_env=False)
        except httpx.HTTPError:
            continue
        raise RuntimeError(f'PORT_{port}_ALREADY_IN_USE')
    specs = {
        'erp': (ROOT, [str(PYTHON), '-m', 'uvicorn', 'erp.app:root_app', '--factory', '--host', '127.0.0.1', '--port', '8020'], ROOT/'var/erp.log'),
        'api': (HUB, [str(PYTHON), '-m', 'uvicorn', 'commerce_hub.entrypoints.api.app:create_app', '--factory', '--host', '127.0.0.1', '--port', '8015'], HUB/'var/runtime/api.log'),
        'worker': (HUB, [str(HUB/'.venv/Scripts/hub.exe'), 'worker', 'analysis'], HUB/'var/runtime/worker.log'),
    }
    children = {}
    try:
        # Docker starts asynchronously; wait for both configured local databases.
        from sqlalchemy import create_engine, text
        from dotenv import dotenv_values
        databases = [dotenv_values(ROOT/'.env')['ERP_DATABASE_URL'], dotenv_values(HUB/'.env')['MYSQL_DSN']]
        for url in databases:
            engine = create_engine(url, connect_args={'connect_timeout': 2})
            try:
                for _ in range(60):
                    try:
                        with engine.connect() as conn:
                            conn.execute(text('SELECT 1'))
                        break
                    except Exception:
                        time.sleep(.5)
                else:
                    raise RuntimeError('LOCAL_DATABASE_NOT_READY')
            finally:
                engine.dispose()
        for name, (cwd, args, path) in specs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('ab') as log:
                children[name] = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
        (ROOT/'var/process.json').write_text(json.dumps({'pid': children['erp'].pid}), encoding='utf8')
        (HUB/'var/runtime/local-processes.json').write_text(json.dumps({k: children[k].pid for k in ['api', 'worker']}), encoding='utf8')
        for _ in range(80):
            for name, child in children.items():
                if child.poll() is not None:
                    raise RuntimeError(name.upper()+'_EXITED_CHECK_LOG')
            try:
                with httpx.Client(timeout=2, trust_env=False) as http:
                    if http.get('http://127.0.0.1:8020/healthz').is_success and http.get('http://127.0.0.1:8015/health/ready').is_success:
                        break
            except httpx.HTTPError:
                pass
            time.sleep(.5)
        else:
            raise RuntimeError('LOCAL_SERVICES_START_TIMEOUT')
        print(json.dumps({'running': True, 'erp': 'http://127.0.0.1:8020/lingxing-erp/',
                          'agents': 'http://127.0.0.1:8015', 'pids': {k: p.pid for k, p in children.items()}}), flush=True)
        while True:
            for name, child in children.items():
                if child.poll() is not None:
                    raise RuntimeError(name.upper()+'_EXITED_CHECK_LOG')
            time.sleep(1)
    except KeyboardInterrupt:
        print('Local ERP and Agent services stopped.', flush=True)
    finally:
        for child in children.values():
            if child.poll() is None:
                subprocess.run(['taskkill.exe', '/PID', str(child.pid), '/T', '/F'], capture_output=True)


if __name__ == '__main__':
    main()
