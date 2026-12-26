import base64, hashlib, json, os, secrets, sqlite3, time
from urllib.parse import urlencode, urlparse
from pathlib import Path

import httpx
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse
from starlette.middleware.sessions import SessionMiddleware

APP_DIR = Path(__file__).parent
DATA_DIR = Path(os.getenv('DATA_DIR', APP_DIR / 'data'))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / 'bridge.sqlite3'
EXPORT_DIR = DATA_DIR / 'exports'
EXPORT_DIR.mkdir(exist_ok=True)

CLIENT_ID = os.getenv('CANVA_CLIENT_ID', '')
CLIENT_SECRET = os.getenv('CANVA_CLIENT_SECRET', '')
REDIRECT_URI = os.getenv('CANVA_REDIRECT_URI', '')
SESSION_SECRET = os.getenv('SESSION_SECRET', '')
TOKEN_ENCRYPTION_KEY = os.getenv('TOKEN_ENCRYPTION_KEY', '')
SCOPES = os.getenv('CANVA_SCOPES', 'design:content:read')
FERNET = Fernet(TOKEN_ENCRYPTION_KEY.encode()) if TOKEN_ENCRYPTION_KEY else None

app = FastAPI(title='Canva Visual Bridge', version='1.0.0')
app.add_middleware(SessionMiddleware, secret_key=SESSION_SECRET or 'development-only-change-me', https_only=os.getenv('COOKIE_SECURE', 'true').lower() == 'true', same_site='lax')


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

with db() as c:
    c.execute('''CREATE TABLE IF NOT EXISTS tokens (user_key TEXT PRIMARY KEY, encrypted TEXT NOT NULL, updated_at INTEGER NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS exports (export_id TEXT PRIMARY KEY, user_key TEXT NOT NULL, design_id TEXT NOT NULL, status TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL)''')


def config_ok():
    missing = [k for k, v in [('CANVA_CLIENT_ID', CLIENT_ID), ('CANVA_CLIENT_SECRET', CLIENT_SECRET), ('CANVA_REDIRECT_URI', REDIRECT_URI), ('SESSION_SECRET', SESSION_SECRET), ('TOKEN_ENCRYPTION_KEY', TOKEN_ENCRYPTION_KEY)] if not v]
    return missing


def user_key(request: Request):
    return request.session.get('user_key')


def get_token(key: str):
    if not FERNET:
        raise HTTPException(503, 'Token encryption is not configured')
    with db() as c:
        row = c.execute('SELECT encrypted FROM tokens WHERE user_key=?', (key,)).fetchone()
    if not row:
        raise HTTPException(401, 'Canva is not connected. Connect Canva first.')
    token = json.loads(FERNET.decrypt(row['encrypted'].encode()).decode())
    expires_at = int(token.get('obtained_at', 0)) + int(token.get('expires_in', 0))
    if token.get('refresh_token') and expires_at and time.time() > expires_at - 90:
        try:
            response = httpx.post('https://api.canva.com/rest/v1/oauth/token', data={
                'grant_type': 'refresh_token', 'refresh_token': token['refresh_token']
            }, auth=(CLIENT_ID, CLIENT_SECRET), timeout=30)
            response.raise_for_status()
            refreshed = response.json()
            refreshed['obtained_at'] = int(time.time())
            save_token(key, refreshed)
            token = refreshed
        except Exception:
            raise HTTPException(502, 'Canva token refresh failed; reconnect Canva.')
    return token


def save_token(key: str, token: dict):
    encrypted = FERNET.encrypt(json.dumps(token).encode()).decode()
    with db() as c:
        c.execute('INSERT INTO tokens(user_key, encrypted, updated_at) VALUES(?,?,?) ON CONFLICT(user_key) DO UPDATE SET encrypted=excluded.encrypted, updated_at=excluded.updated_at', (key, encrypted, int(time.time())))


@app.get('/healthz')
def health():
    return {'status': 'ok', 'service': 'canva-visual-bridge', 'version': '1.0.0'}


@app.get('/', response_class=HTMLResponse)
def home(request: Request):
    connected = bool(user_key(request))
    missing = config_ok()
    status = 'Connected to Canva' if connected else 'Canva not connected'
    config = 'Configuration incomplete: ' + ', '.join(missing) if missing else 'Configuration ready'
    return f'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Canva Visual Bridge</title><style>body{{font:16px system-ui;background:#0b1220;color:#e8eef8;max-width:760px;margin:50px auto;padding:24px}}.card{{background:#121d30;padding:24px;border:1px solid #263852;border-radius:16px}}a,button{{background:#16a085;color:white;padding:12px 18px;border-radius:9px;text-decoration:none;border:0;display:inline-block;margin:8px 0}}code{{color:#7de3d1}}</style></head><body><h1>Canva Visual Bridge</h1><p>Export → Visual QA → Refine</p><div class="card"><h2>{status}</h2><p>{config}</p>{'<a href="/auth/login">Connect Canva</a>' if not connected and not missing else ''}{'<p>Canva authorization is active for this browser session.</p>' if connected else ''}<h3>Current capabilities</h3><ul><li>Canva OAuth 2.0 + PKCE</li><li>Export PNG/JPG/PDF and poll asynchronous jobs</li><li>Download exports to private server storage</li><li>Encrypted token storage</li><li>Visual QA integration endpoint (provider hookup pending)</li></ul><p><small>Never share Client Secret or encryption keys in chat.</small></p></div></body></html>'''


@app.get('/auth/login')
async def auth_login(request: Request):
    missing = config_ok()
    if missing:
        raise HTTPException(503, 'Missing environment configuration: ' + ', '.join(missing))
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).decode().rstrip('=')
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    state = secrets.token_urlsafe(32)
    request.session['pkce_verifier'] = verifier
    request.session['oauth_state'] = state
    params = {'code_challenge': challenge, 'code_challenge_method': 's256', 'scope': SCOPES, 'response_type': 'code', 'client_id': CLIENT_ID, 'state': state, 'redirect_uri': REDIRECT_URI}
    return RedirectResponse('https://www.canva.com/api/oauth/authorize?' + urlencode(params))


@app.get('/auth/callback')
async def auth_callback(request: Request, code: str = '', state: str = '', error: str = ''):
    if error:
        raise HTTPException(400, 'Canva authorization was not completed: ' + error)
    if not code or not state or not secrets.compare_digest(state, request.session.get('oauth_state', '')):
        raise HTTPException(400, 'Invalid OAuth state')
    verifier = request.session.get('pkce_verifier')
    if not verifier:
        raise HTTPException(400, 'PKCE verifier is missing; restart Canva connection')
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post('https://api.canva.com/rest/v1/oauth/token', data={'grant_type':'authorization_code','code':code,'code_verifier':verifier,'redirect_uri':REDIRECT_URI}, auth=(CLIENT_ID, CLIENT_SECRET), headers={'Content-Type':'application/x-www-form-urlencoded'})
    if response.status_code >= 400:
        raise HTTPException(502, 'Canva token exchange failed: ' + response.text[:500])
    token = response.json()
    token['obtained_at'] = int(time.time())
    key = secrets.token_urlsafe(24)
    save_token(key, token)
    request.session.clear()
    request.session['user_key'] = key
    return RedirectResponse('/')


@app.post('/api/exports')
async def create_export(request: Request):
    key = user_key(request)
    if not key:
        raise HTTPException(401, 'Connect Canva first')
    body = await request.json()
    design_id = str(body.get('design_id', '')).strip()
    fmt = str(body.get('format', 'png')).lower()
    if not design_id or len(design_id) > 200:
        raise HTTPException(400, 'design_id is required')
    if fmt not in {'png','jpg','pdf'}:
        raise HTTPException(400, 'Supported formats: png, jpg, pdf')
    token = get_token(key)
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post('https://api.canva.com/rest/v1/exports', headers={'Authorization':'Bearer '+token['access_token'],'Content-Type':'application/json'}, json={'design_id':design_id,'format':{'type':fmt}})
    if response.status_code >= 400:
        raise HTTPException(response.status_code, 'Canva export request failed: '+response.text[:500])
    payload = response.json()
    export_id = payload.get('job', {}).get('id') or payload.get('id')
    if not export_id:
        raise HTTPException(502, 'Canva response did not include an export job ID')
    with db() as c:
        c.execute('INSERT OR REPLACE INTO exports(export_id,user_key,design_id,status,payload,created_at) VALUES(?,?,?,?,?,?)', (export_id,key,design_id,'pending',json.dumps(payload),int(time.time())))
    return {'export_id':export_id,'status':'pending','poll_url':f'/api/exports/{export_id}'}


@app.get('/api/exports/{export_id}')
async def poll_export(request: Request, export_id: str):
    key = user_key(request)
    if not key: raise HTTPException(401, 'Connect Canva first')
    with db() as c:
        row = c.execute('SELECT * FROM exports WHERE export_id=? AND user_key=?', (export_id,key)).fetchone()
    if not row: raise HTTPException(404, 'Export job not found')
    token = get_token(key)
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(f'https://api.canva.com/rest/v1/exports/{export_id}', headers={'Authorization':'Bearer '+token['access_token']})
    if response.status_code >= 400: raise HTTPException(response.status_code, 'Canva export polling failed: '+response.text[:500])
    payload = response.json(); job = payload.get('job', payload)
    status = job.get('status','in_progress')
    with db() as c:
        c.execute('UPDATE exports SET status=?, payload=? WHERE export_id=? AND user_key=?', (status,json.dumps(payload),export_id,key))
    urls = job.get('urls', []) if status == 'success' else []
    return {'export_id':export_id,'status':status,'download_count':len(urls),'download_endpoint':f'/api/exports/{export_id}/download/0' if urls else None,'canva_download_urls_expire_in_hours':24 if urls else None}


@app.get('/api/exports/{export_id}/download/{index}')
async def download_export(request: Request, export_id: str, index: int = 0):
    key = user_key(request)
    if not key: raise HTTPException(401, 'Connect Canva first')
    with db() as c:
        row = c.execute('SELECT payload FROM exports WHERE export_id=? AND user_key=?', (export_id,key)).fetchone()
    if not row: raise HTTPException(404, 'Export job not found')
    payload = json.loads(row['payload']); job = payload.get('job',payload); urls = job.get('urls',[])
    if index < 0 or index >= len(urls): raise HTTPException(404, 'Export file is not ready')
    url = urls[index]; host = (urlparse(url).hostname or '').lower()
    if not (host == 'canva.com' or host.endswith('.canva.com')): raise HTTPException(400, 'Unexpected download host')
    async with httpx.AsyncClient(timeout=90, follow_redirects=True) as client:
        resp = await client.get(url)
    final_host = (urlparse(str(resp.url)).hostname or '').lower()
    if resp.status_code >= 400 or not (final_host == 'canva.com' or final_host.endswith('.canva.com')): raise HTTPException(502, 'Could not securely download Canva export')
    suffix = 'pdf' if 'pdf' in resp.headers.get('content-type','').lower() else 'png'
    path = EXPORT_DIR / f'{export_id}-{index}.{suffix}'
    path.write_bytes(resp.content)
    return FileResponse(path, filename=path.name, media_type=resp.headers.get('content-type','application/octet-stream'))


@app.get('/api/status')
def status(request: Request):
    return {'connected': bool(user_key(request)), 'config_missing': config_ok(), 'vision': 'not_configured'}


@app.post('/api/vision/inspect')
async def vision_inspect():
    raise HTTPException(501, 'Vision provider is not configured. Connect an approved vision provider before enabling automated visual inspection.')
