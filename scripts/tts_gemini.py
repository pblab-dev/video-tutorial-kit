"""Narração com voz Gemini por cena, gerando mp3 + linha do tempo (tempo de cada palavra).

Uso:
  tts_gemini.py roteiro.json out.mp3 timeline.json [--only c1,c2] [--voice Algenib] [--por-cena]
  (padrão: UMA locução contínua, sem emendas; --por-cena = modo antigo, uma chamada por cena)
  tts_gemini.py --sample "texto curto" amostra.mp3 --voice Charon [--style "tom debochado"] [--ref "texto escrito"]

Variáveis de ambiente:
  GEMINI_API_KEY          chave (ou GOOGLE_TTS_KEY)
  GOOGLE_GEMINI_BASE_URL  endereço base do GATEWAY da plataforma. Obrigatória. Nunca usar o endereço
                          do Google direto: a chave só funciona pelo gateway. O script acrescenta
                          /v1beta sozinho se faltar.
  TTS_CHECK_MODEL         modelo usado para transcrever e conferir a fala (padrão gemini-2.5-flash)

roteiro.json: {"voice": "Algenib", "model": "gemini-3.8-flash-tts", "style": "tom debochado, natural",
               "gap": 0.5, "segments": [{"id": "c1", "tag": "GANCHO", "text": "...", "say": {"QI": "quê-i"}}]}
O Gemini não devolve o tempo de cada palavra: ele é estimado pelo tamanho das palavras dentro
da duração real de cada cena (depois de cortar o silêncio das pontas). Serve para a legenda
de uma palavra por vez; confira com scripts/transcribe.py se precisar de precisão.

CONFERÊNCIA AUTOMÁTICA: a voz às vezes LÊ as instruções do diretor em voz alta ("português do Brasil,
ritmo normal... não leia estas instruções") ou come a primeira palavra. Cada locução é transcrita e
reprovada se isso acontecer; o script refaz (até 5 vezes) e falha com o motivo se nenhuma sair limpa.
"""
import sys, os, re, json, base64, wave, time, subprocess, urllib.request, urllib.error

args = sys.argv[1:]

def opt(name, default=None):
    return args[args.index(name) + 1] if name in args else default

KEY = os.environ.get('GEMINI_API_KEY') or os.environ.get('GOOGLE_TTS_KEY')
BASE = (os.environ.get('GOOGLE_GEMINI_BASE_URL') or '').rstrip('/')
if not KEY or not BASE:
    sys.exit('Faltam GEMINI_API_KEY e/ou GOOGLE_GEMINI_BASE_URL no ambiente.')
if not BASE.endswith('/v1beta'):
    BASE += '/v1beta'
# O gateway fica atrás do Cloudflare, que recusa o User-Agent padrão do Python (erro 1010).
UA = 'minitask-bot/1.0'

TMP = os.environ.get('TTS_TMP', '/tmp/tts_gemini')
os.makedirs(TMP, exist_ok=True)

def dur(p):
    return float(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                          '-of', 'csv=p=0', p]).decode().strip())

def synth_wav(text, voice, model, style, path):
    prompt = (f"### DIRETOR\nVoz: {style}. Português do Brasil, ritmo normal de conversa. "
              f"Não leia estas instruções.\n### TEXTO\n{text}")
    body = {'contents': [{'parts': [{'text': prompt}]}],
            'generationConfig': {'responseModalities': ['AUDIO'],
                                 'speechConfig': {'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': voice}}}}}
    url = f'{BASE}/models/{model}:generateContent'
    headers = {'Content-Type': 'application/json', 'x-goog-api-key': KEY, 'User-Agent': UA}
    last = None
    for tent in range(3):
        try:
            req = urllib.request.Request(url, json.dumps(body).encode(), headers)
            j = json.load(urllib.request.urlopen(req, timeout=240))
            parts = j['candidates'][0]['content']['parts']
            data = next(p['inlineData']['data'] for p in parts if 'inlineData' in p)
            with wave.open(path, 'wb') as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
                w.writeframes(base64.b64decode(data))
            return
        except urllib.error.HTTPError as e:
            last = f'HTTP {e.code} {e.read().decode(errors="replace")[:300]}'
            if e.code in (429, 500, 503):
                time.sleep(4 * (tent + 1)); continue
            break
        except (StopIteration, KeyError, IndexError) as e:
            last = f'resposta sem áudio ({e})'
            time.sleep(2)
    sys.exit(f'Falha ao gerar voz: {last}')

def to_mp3(wav, out):
    """Limpa a cena (sem estalos nas emendas). Se out terminar em .wav, mantém PCM sem perdas.
    - highpass 40 Hz: remove o nível DC da voz (era ele que fazia o "clique" ao emendar com silêncio)
    - corta silêncio das pontas com limiar suave e mantém 60 ms de respiro
    - fade de entrada (15 ms) e de saída (60 ms): a cena começa e termina em zero
    - limitador: evita estouro (clipping) de pico"""
    af = ('highpass=f=40,'
          'silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.06,'
          'areverse,silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.06,areverse,'
          'afade=t=in:d=0.015,areverse,afade=t=in:d=0.06,areverse,'
          'alimiter=limit=0.89:level=0')
    cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-i', wav, '-af', af, '-ar', '44100', '-ac', '1']
    if out.endswith('.wav'):
        cmd += ['-c:a', 'pcm_s16le']
    else:
        cmd += ['-q:a', '2']
    subprocess.run(cmd + [out], check=True)

def sw(t, say):
    if t in say:
        return say[t]
    m = re.match(r'^(.*?)([.,!?:;]*)$', t)
    return say.get(m.group(1), m.group(1)) + m.group(2)

def estimate_words(toks, total):
    """Reparte a duração entre as palavras pelo tamanho (+ pausa extra após pontuação)."""
    w = []
    for t in toks:
        base = max(2, len(re.sub(r'[^\wÀ-ÿ]', '', t))) + 1
        if t[-1:] in '.!?':
            base += 3
        elif t[-1:] in ',;:':
            base += 1.5
        w.append(base)
    k = total / sum(w)
    out, t0 = [], 0.0
    for tok, ww in zip(toks, w):
        d = ww * k
        out.append({'w': tok, 's': round(t0, 3), 'e': round(t0 + d * 0.9, 3)})
        t0 += d
    return out

# ---- conferência automática da fala (a voz às vezes LÊ as instruções do diretor ou come a 1ª palavra) ----
VAZOU = ('instruc', 'portugues do brasil', 'ritmo normal', 'diretor', 'nao leia')
SIGLAS = {'seo', 'geo', 'aeo', 'go', 'aio', 'eo', 'so', 'ia', 'ias'}

def _norm(x):
    import unicodedata
    x = unicodedata.normalize('NFKD', x.lower())
    return ''.join(c for c in x if not unicodedata.combining(c))

def transcreve(wav):
    """Transcrição literal pelo gateway (MP3 leve; WAV estoura o tamanho do pedido)."""
    mp3 = wav + '.chk.mp3'
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', wav, '-ac', '1', '-b:a', '64k', mp3], check=True)
    body = {'contents': [{'parts': [
        {'text': 'Transcreva LITERALMENTE este áudio em português, exatamente como soa, sem corrigir nem completar. '
                 'Se a primeira palavra estiver cortada, escreva só o pedaço que soa. Responda só a transcrição.'},
        {'inline_data': {'mime_type': 'audio/mpeg', 'data': base64.b64encode(open(mp3, 'rb').read()).decode()}}]}]}
    os.remove(mp3)
    modelo = os.environ.get('TTS_CHECK_MODEL', 'gemini-2.5-flash')
    req = urllib.request.Request(f'{BASE}/models/{modelo}:generateContent', json.dumps(body).encode(),
                                 {'Content-Type': 'application/json', 'x-goog-api-key': KEY, 'User-Agent': UA})
    try:
        j = json.load(urllib.request.urlopen(req, timeout=180))
        return j['candidates'][0]['content']['parts'][0]['text']
    except Exception:
        return None  # conferência indisponível: não bloqueia, mas avisa

def confere_fala(wav, texto_ref):
    """(ok, motivo). Reprova se a voz leu instruções, começou em outra palavra ou fugiu muito do texto."""
    import difflib
    tr = transcreve(wav)
    if tr is None:
        return True, 'conferência automática indisponível (ouvir com atenção)'
    n_tr = _norm(tr)
    for v in VAZOU:
        if v in n_tr:
            return False, f'a voz leu as instruções ("{v}")'
    a = [w for w in re.findall(r'[a-z]+', _norm(texto_ref)) if w not in SIGLAS]
    b = [w for w in re.findall(r'[a-z]+', n_tr) if w not in SIGLAS]
    if not b or b[0] != a[0]:
        return False, f'começou em "{b[0] if b else "?"}" em vez de "{a[0]}"'
    sim = difflib.SequenceMatcher(None, a, b).ratio()
    if sim < 0.85:
        return False, f'texto falado diferente do roteiro (semelhança {sim:.2f})'
    return True, f'conferida (semelhança {sim:.2f})'

def find_silences(path, thr='-38dB', mind=0.12):
    r = subprocess.run(['ffmpeg', '-hide_banner', '-i', path, '-af', f'silencedetect=n={thr}:d={mind}',
                        '-f', 'null', '-'], capture_output=True, text=True).stderr
    st = [float(x) for x in re.findall(r'silence_start: (\S+)', r)]
    en = [float(x) for x in re.findall(r'silence_end: (\S+)', r)]
    return list(zip(st, en))

def corta_lead_in(wav):
    """A voz às vezes devolve a PRIMEIRA palavra cortada (começa no meio da sílaba). Solução: o roteiro
    traz 'lead_in' (ex.: 'Pronto.'), uma palavra descartável falada antes do texto. Aqui ela é
    removida: o áudio passa a começar logo depois do fim dela (primeira pausa >= 0,2 s)."""
    sil = find_silences(wav, thr='-40dB', mind=0.2)
    if not sil:
        sys.exit('lead_in: não achei a pausa depois da palavra descartável; refaça a locução')
    a, b = sil[0]
    # corta logo depois do fim da palavra descartável (não no fim da pausa): assim uma sílaba
    # inicial suave (ex.: o 'En' de 'Então') não é confundida com silêncio e não some
    ini = max(0.0, a + 0.04)
    tmp = wav + '.lead.wav'
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-ss', f'{ini:.3f}', '-i', wav, '-c:a', 'pcm_s16le', tmp], check=True)
    os.replace(tmp, wav)
    print('lead_in removido: %.2f s' % ini)

def inicio_cortado(wav, janela=0.03, limiar_db=-35.0):
    """True se o áudio já começa com som forte (sem nenhum silêncio antes): sinal de 1ª sílaba cortada."""
    import struct, math
    with wave.open(wav) as w:
        sr, ch = w.getframerate(), w.getnchannels()
        raw = w.readframes(int(sr * janela))
    d = struct.unpack('<%dh' % (len(raw) // 2), raw)
    rms = math.sqrt(sum(x * x for x in d) / max(1, len(d)))
    return 20 * math.log10(rms / 32768 + 1e-9) > limiar_db

# ---- modo amostra ----
if '--sample' in args:
    text = opt('--sample'); out = args[args.index('--sample') + 2]
    voice = opt('--voice', 'Charon'); model = opt('--model', 'gemini-3.8-flash-tts')
    style = opt('--style', 'tom natural e claro')
    wav = f'{TMP}/amostra.wav'
    os.makedirs(os.path.dirname(out) or '.', exist_ok=True)
    ref = opt('--ref', text)  # texto escrito (sem grafia de pronúncia) para conferir
    # A voz costuma devolver a 1ª sílaba cortada (ex.: 'Então' vira 'Tão'). Por isso fala antes uma
    # palavra descartável ('Pronto.'), que é removida na pausa seguinte. --lead "" desliga.
    lead = opt('--lead', 'Pronto.')
    falado = (lead + '\n\n' + text) if lead else text
    for tent in range(5):
        synth_wav(falado, voice, model, style, wav)
        if lead:
            try:
                corta_lead_in(wav)
            except SystemExit as e:
                print('tentativa', tent + 1, '->', e, flush=True); continue
        if inicio_cortado(wav):
            print('tentativa', tent + 1, '-> início cortado (a 1ª sílaba já começa no máximo)', flush=True); continue
        to_mp3(wav, out)
        ok, motivo = confere_fala(out, ref)
        print('tentativa', tent + 1, '->', motivo, flush=True)
        if ok:
            break
    else:
        sys.exit('Falha: nenhuma tentativa saiu limpa (' + motivo + ')')
    print('ok', out, round(dur(out), 2), 's')
    sys.exit()

# ---- modo roteiro ----
roteiro, out_mp3, out_json = args[0:3]
cfg = json.load(open(roteiro, encoding='utf-8'))
only = opt('--only').split(',') if '--only' in args else None
voice = opt('--voice', cfg.get('voice', 'Charon'))
model = cfg.get('model', 'gemini-3.8-flash-tts')
style = cfg.get('style', 'tom natural e claro')
gap = cfg.get('gap', 0.5)

def corta_ruido_final(src, dst, thr_db=-60.0, gap_min=0.08, max_cauda=0.8):
    """O Gemini às vezes solta um estouro/ruído (quase quadrado, no pico máximo) DEPOIS de terminar a fala.
    Acha a última pausa de pelo menos gap_min s; se o que vem depois dela dura no máximo max_cauda s
    e tem cara de ruído (pico encostado no máximo e fator de crista baixo, ao contrário da voz), corta ali."""
    import struct, math
    with wave.open(src) as w:
        sr, n, ch = w.getframerate(), w.getnframes(), w.getnchannels()
        raw = w.readframes(n)
    d = struct.unpack('<%dh' % (n * ch), raw)
    passo = max(1, int(sr * 0.01))
    lim = 32768 * 10 ** (thr_db / 20)
    rms = [math.sqrt(sum(x * x for x in d[i * ch:(i + passo) * ch]) / (passo * ch))
           for i in range(0, n - passo, passo)]
    need = max(1, int(round(gap_min / 0.01)))
    # última pausa longa (>= gap_min) que tenha som depois dela
    i, pausa_fim, pausa_ini = len(rms) - 1, None, None
    while i >= 0:
        if rms[i] < lim:
            e = i
            while i >= 0 and rms[i] < lim:
                i -= 1
            if e - i >= need and e < len(rms) - 1:
                pausa_ini, pausa_fim = i + 1, e + 1
                break
        else:
            i -= 1
    corte = n
    if pausa_fim is not None:
        ini = pausa_fim * passo
        cauda = d[ini * ch:]
        dur_c = len(cauda) / ch / sr
        pico = max(abs(x) for x in cauda)
        rm = math.sqrt(sum(x * x for x in cauda) / len(cauda))
        crista = pico / rm if rm else 99
        if dur_c <= max_cauda and pico >= 32000 and crista < 2.2:
            corte = pausa_ini * passo + int(sr * 0.05)
            print('ruído no fim removido: %.2f s de cauda (corte em %.2f s)' % (dur_c, corte / sr))
    if corte == n:
        # 2º tipo: chiado curto e forte (muitas passagens por zero, > 3500 Hz) logo depois de um respiro
        # baixo (< -40 dB) no último 1,2 s. Soa como "corte" no fim da narração. Corta no respiro.
        P = max(1, int(sr * 0.005)); win = []
        for i in range(max(0, n - int(sr * 1.2)), n - P, P):
            seg = d[i * ch:(i + P) * ch:ch]
            r = math.sqrt(sum(x * x for x in seg) / len(seg)); db = 20 * math.log10(r / 32768 + 1e-9)
            z = sum(1 for a, b in zip(seg, seg[1:]) if (a < 0) != (b < 0)) / len(seg) * sr / 2
            win.append((i, db, z))
        for k in range(4, len(win)):
            i, db, z = win[k]
            quietos = [j for j in range(max(0, k - 10), k) if win[j][1] < -40]
            if db > -16 and z > 3500 and quietos:
                corte = win[max(quietos)][0] + P
                print('chiado no fim removido: corte em %.3f s (ruído em %.3f s, %.1f dB, %d Hz)' % (corte / sr, i / sr, db, z))
                break
    with wave.open(dst, 'wb') as o:
        o.setnchannels(ch); o.setsampwidth(2); o.setframerate(sr)
        o.writeframes(raw[:corte * ch * 2])

def clean_take(wav, out):
    """Locução ÚNICA (sem emendas): só tira DC, apara as pontas e limita o pico."""
    af = ('highpass=f=40,'
          'silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.08,'
          'areverse,silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.12,areverse,'
          'afade=t=in:d=0.02,areverse,afade=t=in:d=0.15,areverse,'
          'alimiter=limit=0.89:level=0')
    cortado = wav + '.cut.wav'
    corta_ruido_final(wav, cortado)
    cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-i', cortado, '-af', af, '-ar', '44100', '-ac', '1']
    cmd += ['-c:a', 'pcm_s16le'] if out.endswith('.wav') else ['-q:a', '2']
    subprocess.run(cmd + [out], check=True)

def modo_continuo():
    """UMA chamada de voz para o texto inteiro (sem emendar cenas): sem cortes audíveis."""
    segs = [sg for sg in cfg['segments'] if not only or sg['id'] in only]
    spoken = []
    for sg in segs:
        say = sg.get('say', {})
        spoken.append(' '.join(sw(t, say) for t in sg['text'].split()))
    texto = '\n\n'.join(spoken)
    lead = cfg.get('lead_in')
    if lead:
        texto = lead + ' ' + texto
    raw, wav = f'{TMP}/take_raw.wav', f'{TMP}/take.wav'
    syl = len(texto.replace('\n', '')) - (len(lead) if lead else 0)
    ref = ' '.join(sg['text'] for sg in segs)
    best = None
    for tent in range(5):
        if os.environ.get('TTS_REUSE_RAW') and os.path.exists(raw):
            pass  # reprocessa a locução já gerada (não chama a voz de novo)
        else:
            synth_wav(texto, voice, model, style + '. Uma única locução contínua, pausa curta entre parágrafos', raw)
            if lead:
                corta_lead_in(raw)
            if inicio_cortado(raw):
                print('tentativa', tent + 1, '-> início cortado (a 1ª sílaba já começa no máximo)', flush=True)
                continue
        clean_take(raw, wav)
        d = dur(wav)
        ok, motivo = confere_fala(wav, ref)
        print('tentativa', tent + 1, '->', motivo, flush=True)
        if not ok:
            if os.environ.get('TTS_REUSE_RAW'):
                sys.exit('Locução reaproveitada reprovada: ' + motivo)
            continue
        if best is None or d < best[0]:
            best = (d, f'{TMP}/take_best.wav'); subprocess.run(['cp', wav, best[1]], check=True)
        if syl / d >= 11.5:  # fala normal ~12-15 caracteres/s; abaixo disso o modelo arrastou
            break
        print('locução lenta (', round(syl / d, 1), 'chars/s ), tentando outra mais ágil')
    if best is None:
        sys.exit('Falha: nenhuma locução saiu limpa em 5 tentativas (a voz leu instruções ou fugiu do texto)')
    subprocess.run(['cp', best[1], wav], check=True)
    total = dur(wav)
    sil = find_silences(wav)
    # peso (tamanho) de cada cena -> fronteira estimada; depois "gruda" na pausa real mais próxima
    pesos = [len(x) for x in spoken]; k = total / sum(pesos)
    acum = 0.0; bounds = [0.0]
    for i, pw in enumerate(pesos[:-1]):
        acum += pw * k
        # só pausas >= 0,3 s e depois da fronteira anterior; vence a pausa mais longa e mais perto da estimativa
        ant = bounds[-1][1] if isinstance(bounds[-1], tuple) else bounds[-1]
        cand = [((a + b) / 2, a, b) for a, b in sil if b - a >= 0.3 and ant < a < total - 0.3]
        cand = [c for c in cand if abs(c[0] - acum) <= 1.5]
        if cand:
            m, a, b = max(cand, key=lambda c: (c[2] - c[1]) - 0.3 * abs(c[0] - acum))
            bounds.append((a, b))
        else:
            bounds.append((acum, acum))
    starts, ends = [0.0], []
    for b in bounds[1:]:
        ends.append(b[0]); starts.append(b[1])
    ends.append(total)
    t_json = []
    for sg, sp, a, b in zip(segs, spoken, starts, ends):
        toks = sg['text'].split()
        d = max(0.2, b - a)
        w = estimate_words(toks, d)
        t_json.append({'id': sg['id'], 'tag': sg.get('tag', ''), 'start': round(a, 3), 'dur': round(d, 3),
                       'words': [{'w': x['w'], 's': round(x['s'] + a, 3), 'e': round(x['e'] + a, 3)} for x in w]})
        print(sg['id'], round(a, 2), '->', round(b, 2), 's')
    os.makedirs(os.path.dirname(out_mp3) or '.', exist_ok=True)
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', wav, '-q:a', '2', out_mp3], check=True)
    json.dump({'duration': dur(out_mp3), 'modo': 'continuo', 'segments': t_json},
              open(out_json, 'w'), ensure_ascii=False, indent=1)
    print('total', round(dur(out_mp3), 2), 's (locução única, sem emendas)')

if '--por-cena' not in args:
    modo_continuo()
    sys.exit()

parts = []
for seg in cfg['segments']:
    if only and seg['id'] not in only:
        continue
    toks = seg['text'].split()
    say = seg.get('say', {})
    spoken = ' '.join(sw(t, say) for t in toks)
    wav, mp3 = f"{TMP}/{seg['id']}_raw.wav", f"{TMP}/{seg['id']}.wav"
    # às vezes o modelo lê as instruções em voz alta (cena fica longa demais): refaz até 4 vezes
    best = None
    for tent in range(4):
        synth_wav(spoken, voice, model, style, wav)
        to_mp3(wav, mp3)
        d = dur(mp3)
        ritmo = len(spoken) / d
        ok, motivo = confere_fala(mp3, seg['text'])
        print(seg['id'], 'tentativa', tent + 1, '->', motivo, flush=True)
        if not ok:
            continue
        if best is None or d < best[0]:
            best = (d, f'{TMP}/{seg["id"]}_best.wav')
            subprocess.run(['cp', mp3, best[1]], check=True)
        if ritmo >= 9:
            break
        print(seg['id'], 'ficou lenta (', round(ritmo, 1), 'chars/s ), refazendo')
    if best is None:
        sys.exit(f"Falha: cena {seg['id']} não saiu limpa em 4 tentativas")
    subprocess.run(['cp', best[1], mp3], check=True)
    d = dur(mp3)
    parts.append((mp3, estimate_words(toks, d), d, seg))
    print(seg['id'], round(d, 2), 's', len(spoken), 'chars')

sil = f'{TMP}/sil.wav'
subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=mono',
                '-t', str(gap), '-c:a', 'pcm_s16le', '-ar', '44100', sil], check=True)
t0, tl = 0.0, []
with open(f'{TMP}/list.txt', 'w') as f:
    for p, w, d, seg in parts:
        f.write(f"file '{p}'\nfile '{sil}'\n")
        tl.append({'id': seg['id'], 'tag': seg.get('tag', ''), 'start': round(t0, 3), 'dur': round(d, 3),
                   'words': [{'w': x['w'], 's': round(x['s'] + t0, 3), 'e': round(x['e'] + t0, 3)} for x in w]})
        t0 += d + gap
os.makedirs(os.path.dirname(out_mp3) or '.', exist_ok=True)
subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', f'{TMP}/list.txt',
                '-ar', '44100', '-ac', '1', '-q:a', '2', out_mp3], check=True)
json.dump({'duration': dur(out_mp3), 'segments': tl}, open(out_json, 'w'), ensure_ascii=False, indent=1)
print('total', round(dur(out_mp3), 2), 's')
