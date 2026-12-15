"""Prepare short-lived private browser login input; no credentials are printed."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT.parent/'commerce-ai-hub'
sys.path.insert(0, str(HUB/'src')); os.chdir(HUB)
from commerce_hub.bootstrap.settings import Settings
s=Settings()
path=ROOT/'var/browser-login-input.json'
path.write_text(json.dumps({'username':'support-a','password':s.demo_password_a.get_secret_value()}), encoding='utf8')
print(json.dumps({'prepared':True}))
