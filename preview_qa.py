"""Read-only BMS site visual QA. No forms, trackers, checkout, or write APIs."""
import os, re, html, mimetypes, secrets
from pathlib import Path
from urllib.parse import urlsplit, unquote
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
ROOT=Path(__file__).resolve().parent
PAGES={'index.html','about.html','provider-network.html'}
CSP="default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; frame-src 'self'; frame-ancestors 'self'; script-src 'none'; connect-src 'none'; form-action 'none'; base-uri 'none'; object-src 'none'"
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def send(self,code,body,kind='text/html; charset=utf-8'):
  if isinstance(body,str):body=body.encode()
  self.send_response(code);self.send_header('Content-Type',kind);self.send_header('Content-Security-Policy',CSP);self.send_header('X-Robots-Tag','noindex, nofollow, noarchive');self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','no-referrer');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
 def do_GET(self):
  route=unquote(urlsplit(self.path).path)
  if route=='/health':return self.send(200,'{"status":"ok","mode":"read-only-visual-qa"}','application/json')
  if route=='/robots.txt':return self.send(200,'User-agent: *\nDisallow: /','text/plain')
  token=os.environ.get('PREVIEW_ACCESS','')
  if len(token)<32 or not route.startswith('/'+token+'/'):return self.send(404,'Not found')
  route=route[len(token)+2:]
  if route in ('','review'):
   return self.send(200,'<!doctype html><html lang="en"><meta name="viewport" content="width=device-width, initial-scale=1"><title>BMS website QA</title><style>body{font:15px system-ui;background:#f2f4f7;margin:24px;color:#253445}a{color:#203e63}iframe{border:1px solid #aab3c0;background:#fff;display:block;margin-bottom:28px}nav{display:flex;gap:16px;flex-wrap:wrap}h1{font-size:24px}section{overflow:auto}</style><h1>Bonita Multi-Services — website review</h1><p>Draft preview only. Links, scripts, analytics and form actions are disabled.</p><nav>'+''.join('<a href="review/'+p+'">'+p+'</a>' for p in sorted(PAGES))+'</nav><section><h2>Mobile · 390 pixels</h2><iframe title="Mobile home page" width="390" height="847" src="index.html"></iframe><h2>Desktop · 1280 pixels</h2><iframe title="Desktop home page" width="1280" height="800" src="index.html"></iframe></section></html>')
  if route.startswith('review/') and route[7:] in PAGES:
   p=html.escape(route[7:]);return self.send(200,f'<!doctype html><html lang="en"><meta name="viewport" content="width=device-width, initial-scale=1"><title>BMS visual QA — {p}</title><style>body{{font:15px system-ui;background:#f2f4f7;margin:24px;color:#253445}}iframe{{border:1px solid #aab3c0;background:#fff;display:block;margin-bottom:28px}}section{{overflow:auto}}</style><h1>Visual QA: {p}</h1><p><a href="../review">All pages</a> · Read-only staged content</p><section><h2>Mobile · 390 pixels</h2><iframe title="Mobile preview" width="390" height="847" src="../{p}"></iframe><h2>Desktop · 1280 pixels</h2><iframe title="Desktop preview" width="1280" height="800" src="../{p}"></iframe></section></html>')
  if route in PAGES:
   data=(ROOT/route).read_text()
   # Keep exact draft styling/content and local anchor targets. No scripts or forms run.
   data=re.sub(r'<script\b[^>]*>.*?</script>','',data,flags=re.I|re.S)
   data=re.sub(r'(?i)href=(["\'])([^"\']+)\1',lambda m:m[0] if m[2].startswith('#') or m[2].split('?')[0].endswith('.css') else 'href="#"',data)
   # The browser also enforces CSP form-action/connect-src none.
   return self.send(200,data)
  f=(ROOT/route).resolve()
  if ROOT not in f.parents or not f.is_file() or not (route.endswith('.css') or (route.startswith('assets/') and f.suffix.lower() in ('.jpg','.jpeg','.png','.webp','.gif','.woff','.woff2','.ico','.svg'))):return self.send(404,'Not found')
  return self.send(200,f.read_bytes(),mimetypes.guess_type(f.name)[0] or 'application/octet-stream')
if __name__=='__main__':ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','10000'))),Handler).serve_forever()
