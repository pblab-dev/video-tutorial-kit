"""uso: transcribe_gemini.py audio.(mp3|wav) [modelo] -> transcrição literal pelo gateway (conferir início/pronúncia)"""
import sys, os, json, base64, urllib.request
p = sys.argv[1]; model = sys.argv[2] if len(sys.argv) > 2 else 'gemini-2.5-flash'
base = os.environ['GOOGLE_GEMINI_BASE_URL'].rstrip('/')
if not base.endswith('/v1beta'): base += '/v1beta'
import subprocess, tempfile
t = None
if not p.endswith('.mp3'):  # WAV estoura o limite do pedido: manda MP3 leve
    tmp_dir = os.environ.get('TTS_TMP', '/tmp/tts_gemini'); os.makedirs(tmp_dir, exist_ok=True)  # pasta pode não existir numa instalação nova
    fd, t = tempfile.mkstemp(suffix='.mp3', dir=tmp_dir); os.close(fd)
    subprocess.run(['ffmpeg','-y','-loglevel','error','-i',p,'-ac','1','-b:a','64k',t], check=True); p = t
mime = 'audio/mpeg'
audio_b64 = base64.b64encode(open(p, 'rb').read()).decode()
if t: os.remove(t)  # apaga a cópia provisória
body = {'contents': [{'parts': [
    {'text': 'Transcreva LITERALMENTE este áudio em português, exatamente como soa, sem corrigir. '
             'Se a primeira palavra estiver cortada ou incompleta, escreva só o pedaço que soa (ex.: "tão" em vez de "então"). '
             'Siglas: escreva como foram pronunciadas (ex.: "és-i-ôu"). Depois, numa linha "PRIMEIRA PALAVRA:", diga a primeira palavra ouvida.'},
    {'inline_data': {'mime_type': mime, 'data': audio_b64}}]}]}
req = urllib.request.Request(f'{base}/models/{model}:generateContent', data=json.dumps(body).encode(),
      headers={'Content-Type': 'application/json', 'x-goog-api-key': os.environ['GEMINI_API_KEY'], 'User-Agent': 'minitask-bot/1.0'})
try:
    r = json.load(urllib.request.urlopen(req, timeout=180))
    print(r['candidates'][0]['content']['parts'][0]['text'])
except urllib.error.HTTPError as e:
    print('HTTP', e.code, e.read().decode(errors='replace')[:300])
