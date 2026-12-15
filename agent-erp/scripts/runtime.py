"""Manage only this independent ERP's verified local HTTP process."""
import argparse,json,os,subprocess,sys,time
from pathlib import Path
import httpx

ROOT=Path(__file__).resolve().parents[1]
PYTHON=ROOT.parent/'commerce-ai-hub/.venv/Scripts/python.exe'
STATE=ROOT/'var/process.json'

def identity(pid):
    try:
        result=subprocess.check_output(['wmic.exe','process','where',f'ProcessId={pid}','get','CommandLine','/value'],
            text=True,errors='replace',timeout=5)
    except (OSError,subprocess.SubprocessError):
        return False
    return 'erp.app:root_app' in result and '--port 8020' in result and str(PYTHON).casefold() in result.casefold()

def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['start','stop','status']);args=parser.parse_args()
    pid=json.loads(STATE.read_text('utf8'))['pid'] if STATE.exists() else None
    running=bool(pid and identity(pid))
    if args.action=='stop':
        if running:subprocess.run(['taskkill.exe','/PID',str(pid),'/T','/F'],check=True,capture_output=True)
        STATE.unlink(missing_ok=True);print(json.dumps({'running':False}));return
    if args.action=='start' and not running:
        try:
            r=httpx.get('http://127.0.0.1:8020/healthz',timeout=2,trust_env=False)
        except httpx.HTTPError:r=None
        if r is not None:raise SystemExit('PORT_8020_ALREADY_IN_USE')
        ROOT.joinpath('var').mkdir(exist_ok=True)
        with (ROOT/'var/erp.log').open('ab') as log:
            child=subprocess.Popen([str(PYTHON),'-m','uvicorn','erp.app:root_app','--factory','--host','127.0.0.1','--port','8020'],
                cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP|subprocess.DETACHED_PROCESS)
        pid=child.pid
        STATE.write_text(json.dumps({'pid':pid}),encoding='utf8')
        for _ in range(40):
            if child.poll() is not None:raise SystemExit('ERP_START_FAILED_CHECK_var/erp.log')
            try:
                r=httpx.get('http://127.0.0.1:8020/healthz',timeout=2,trust_env=False)
                if r.is_success and r.json().get('system')=='OWN_ERP':break
            except httpx.HTTPError:pass
            time.sleep(.5)
        else:raise SystemExit('ERP_HEALTH_TIMEOUT')
    try:
        r=httpx.get('http://127.0.0.1:8020/healthz',timeout=3,trust_env=False)
        print(json.dumps({'pid':pid,'running':r.is_success,'health':r.json()}))
    except httpx.HTTPError:print(json.dumps({'pid':pid,'running':False}))

if __name__=='__main__':main()
