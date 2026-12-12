"""Minsk Radar. Only reviewed events are copied to the public site."""
import argparse, datetime as dt, json, os, re, shutil, subprocess, tempfile, time
from pathlib import Path
from urllib.parse import urlsplit, urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from collections import Counter
from http import HTTPStatus
import traceback
import sys

def log(message):
    print(dt.datetime.now(TZ).strftime('%H:%M:%S %z'), message, flush=True)

def step(name, fn, *args):
    started = time.monotonic()
    log(f'→ {name}')
    try:
        result = fn(*args)
    except Exception as exc:
        if not hasattr(exc, 'stage'):
            exc.stage = name
        raise
    log(f'✓ {name} ({time.monotonic()-started:.1f}s)')
    return result

def reason(exc):
    # Never print arbitrary exception strings, command arguments or signed URLs.
    if isinstance(exc, HTTPError):
        return f'HTTP {exc.code}'
    if isinstance(exc, subprocess.CalledProcessError):
        detail = (exc.stderr or b'').lower()
        for marker in (b'invalid data found', b'error opening data file', b'failed loading language',
                       b'permission denied', b'out of memory', b'decoder not found'):
            if marker in detail:
                return f'exit {exc.returncode}: {marker.decode()}'
        return f'exit {exc.returncode}'
    if isinstance(exc, subprocess.TimeoutExpired):
        return f'timeout {exc.timeout}s'
    if isinstance(exc, KeyError) and exc.args[0] in ('imageUrl','videoUrl','takenAt','APIFY_TOKEN','data','defaultDatasetId'):
        return 'missing '+exc.args[0]
    if str(exc) in ('No frames','Unsupported media host','Media size','Invalid Apify run ID',
                    'Wrong actor','FAILED','TIMED-OUT','ABORTED','Missing media URL'):
        return str(exc)
    return type(exc).__name__

def failure(exc, fallback):
    stage = getattr(exc,'stage',fallback)
    host = ''
    if isinstance(exc, HTTPError):
        domain = urlsplit(exc.url).hostname or ''
        if re.fullmatch(r'[a-z0-9.-]+',domain):
            host = domain
    line = next((f.lineno for f in reversed(traceback.extract_tb(exc.__traceback__))
                 if f.filename == __file__), '?')
    detail = reason(exc)
    if isinstance(exc,HTTPError) and exc.code in HTTPStatus._value2member_map_:
        detail += ' '+HTTPStatus(exc.code).phrase
    log(f'✗ {stage} | {detail} | {host} | radar.py:{line}')
    return stage,host,line

def summary(text):
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf8') as file:
            file.write(text+'\n')

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
TZ = dt.timezone(dt.timedelta(hours=3))
API = 'https://api.apify.com/v2/'
PROFILE = re.compile(r'[a-z0-9._]{1,30}')

def read(name):
    return json.loads((DATA / (name+'.json')).read_text(encoding='utf8'))

def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2)+'\n', encoding='utf8')

def build():
    events = read('events')
    ids = set()
    for e in events:
        assert all(e.get(k) for k in ('id','title','venue','start','source','category','status'))
        assert e['id'] not in ids and PROFILE.fullmatch(e['source'])
        ids.add(e['id'])
        for key in ('start','end'):
            if e.get(key):
                dt.datetime.strptime(e[key], '%Y-%m-%dT%H:%M')
        assert not e.get('end') or e['end'] > e['start']
        assert e.get('price') is None or isinstance(e['price'], (int,float))
    dest = ROOT/'public'
    dest.mkdir(exist_ok=True)
    for name in ('index.html','style.css','app.js'):
        shutil.copyfile(ROOT/'site'/name,dest/name)
    write(dest/'events.json',events)

def api(path, payload=None):
    req = Request(API+path, data=json.dumps(payload).encode() if payload else None,
                  headers={'Authorization':'Bearer '+os.environ['APIFY_TOKEN'],'Content-Type':'application/json'})
    with build_opener(NoRedirect()).open(req, timeout=85) as r:
        return json.load(r)

def collect(sources):
    rid = os.getenv('RUN_ID','')
    if not rid:
        opts = urlencode({'maxTotalChargeUsd':'0.05','timeout':240})
        run = step('Apify: новый сбор',api,'acts/deepmine~instagram-stories-scraper/runs?'+opts,
                  dict(usernames=list(sources),content='stories',maxAgeHours=24,resolveMediaUrls=True))['data']
        rid = run['id']
    if not re.fullmatch('[a-zA-Z0-9]+',rid):
        raise ValueError('Invalid Apify run ID')
    print('Apify run:',rid,flush=True)
    for _ in range(50):
        run = step('Apify: статус',api,'actor-runs/'+rid+'?waitForFinish=15')['data']
        if run['status']=='SUCCEEDED':
            if run['actId']!='lTVsitqJtpAbWy8ni':
                raise ValueError('Wrong actor')
            return step('Apify: чтение набора',api,'datasets/'+run['defaultDatasetId']+'/items?clean=true&limit=1000')
        if run['status'] not in ('READY','RUNNING'):
            raise RuntimeError(run['status'])
        time.sleep(2)
    raise TimeoutError('Apify')

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None

def media(url, target):
    if not url:
        raise ValueError('Missing media URL')
    u = urlsplit(url)
    if u.scheme!='https' or not (u.hostname or '').endswith(('.cdninstagram.com','.fbcdn.net','.insnoop.com')) or u.port or u.username:
        raise ValueError('Unsupported media host')
    for attempt in range(3):
        log(f'Загрузка {u.hostname} | попытка {attempt+1}/3')
        try:
            with build_opener(NoRedirect()).open(url,timeout=25) as r:
                blob = r.read(32*1024*1024+1)
            break
        except HTTPError as exc:
            exc.close()
            if attempt == 2 or exc.code not in (408,500,502,503,504):
                raise
            log(f'HTTP {exc.code} | повтор через {2**attempt} с')
            time.sleep(2**attempt)
    if not blob or len(blob)>32*1024*1024:
        raise ValueError('Media size')
    target.write_bytes(blob)
    log(f'Получено {len(blob)} байт')

def recognize(row):
    video = row.get('mediaType')=='video'
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        f = folder/'input'
        step('Загрузка медиа',media,row.get('videoUrl' if video else 'imageUrl'), f)
        def run(*cmd):
            return step(cmd[0], lambda: subprocess.run(cmd,check=True,timeout=45,
                        stdout=subprocess.PIPE,stderr=subprocess.PIPE).stdout.decode())
        filters = ('fps=1/3:round=up,' if video else '')+'scale=900:-2,format=gray'
        run('ffmpeg','-nostdin','-protocol_whitelist','file','-threads','2','-i',str(f),
            '-vf',filters,'-frames:v','5' if video else '1',str(folder/'%d.png'))
        frames = sorted(folder.glob('*.png'))
        log(f'FFmpeg | кадров: {len(frames)}')
        if not frames:
            raise ValueError('No frames')
        return '\n'.join(dict.fromkeys(run('tesseract',str(pic),'stdout','-l','rus+eng','--psm','11').strip() for pic in frames))

def parse(text, posted):
    m = re.search(r'(?<![\d.])(\d{1,2})[./](\d{1,2})(?:[./](20\d\d))?(?![\d.])',text)
    date = None
    if m:
        d,mo,y = m.groups()
        try:
            date = dt.date(int(y or posted.year),int(mo),int(d))
            if not y and (posted-date).days>180:
                date = date.replace(year=date.year+1)
        except ValueError:
            date = None
    hours = re.search(r'\b([01]?\d|2[0-3]):([0-5]\d)(?:\s*[-–—]\s*([01]?\d|2[0-3]):([0-5]\d))?',text)
    price = re.search(r'\b(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:BYN|руб|бел\.?\s*р)\b',text,re.I)
    start = end = None
    if date and hours:
        h,m,h2,m2 = hours.groups()
        start = dt.datetime.combine(date,dt.time(int(h),int(m)))
        if h2:
            end = start.replace(hour=int(h2),minute=int(m2))
            if end<=start:
                end += dt.timedelta(days=1)
    return dict(start=start and start.isoformat(timespec='minutes'),end=end and end.isoformat(timespec='minutes'),
                date=str(date) if date else None,price=float(price[1].replace(',','.')) if price else None,
                change=bool(re.search('отмен|перенос|перенес|перенёс|cancel|postpon',text,re.I)))

def process(rows,sources,seen,events,ocr=recognize):
    results, errors = [], []
    for index,r in enumerate(rows,1):
        prefix = f'[{index}/{len(rows)}]'
        if not isinstance(r,dict):
            log(f'{prefix} Ошибка формата записи')
            errors.append(['unknown','Invalid row','','unknown',str(index),'Метаданные','-'])
            continue
        user = str(r.get('username','')).lower()
        if user not in sources or r.get('kind')!='story':
            log(f'{prefix} Пропуск: профиль вне списка или не сторис')
            continue
        match = re.search(r'/stories/[^/]+/(\d+)',str(r.get('storyUrl') or ''))
        sid = str(r.get('storyId') or (match and match[1]) or '')
        key = user+':'+(sid or str(r.get('takenAt')))
        label = key if re.fullmatch(r'[a-z0-9._]+:[0-9TZ.:+ -]{1,40}',key) else f'row-{index}'
        kind = r.get('mediaType') if r.get('mediaType') in ('video','image') else 'unknown'
        log(f'{prefix} {label} | {kind}')
        if key in seen:
            log('Пропуск: уже обработано')
            continue
        try:
            stage = 'Метаданные: takenAt'
            posted = dt.datetime.fromisoformat(r['takenAt'].replace('Z','+00:00')).astimezone(TZ).date()
            stage = 'Распознавание'
            text = ocr(r)
            stage = 'Разбор текста и проверка дублей'
            draft = parse(text,posted)
            venue = sources[user]
            hits = [e['id'] for e in events if sid in e.get('stories',[]) or
                    (draft['start'] and e['start']==draft['start'] and venue==e['venue'])]
            results.append(dict(key=key,source=user,venue=venue,possibleDuplicates=hits,
                                text=text[:4000],**draft))
            seen.add(key)
            log(f'{prefix} OK | символов: {len(text)} | совпадений: {len(hits)}')
        except Exception as exc:
            stage,host,line = failure(exc,stage)
            errors.append([user,reason(exc),host,kind,label,stage,line])
    return results,errors

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action',choices=['build','collect'])
    if parser.parse_args().action=='build':
        return build()
    sources,seen = step('Источники',read,'sources'),set(step('История',read,'seen'))
    rows = step('Apify',collect,sources)
    items,errors = step('Обработка',process,rows,sources,seen,step('Афиша',read,'events'))
    overview = (f'Получено: {len(rows)} · Обработано: {len(items)} · '
                f'Пропущено: {len(rows)-len(items)-len(errors)} · Ошибок: {len(errors)}')
    log(overview)
    summary('## Minsk Radar\n\n'+overview)
    if errors:
        summary('\n| Сторис | Тип | Этап | Ошибка | Домен | radar.py |\n|---|---|---|---|---|---|')
        for _,why,host,kind,label,stage,line in errors:
            summary(f'| {label} | {kind} | {stage} | {why} | {host} | {line} |')
    step('Сохранение review.json',write,ROOT/'review.json',dict(total=len(rows),items=items,errors=errors))
    step('Сохранение истории',write,DATA/'seen.json',sorted(seen))
    print('Stories:',len(rows),'New:',len(items),'Errors:',len(errors))
    for reason,count in Counter(e[1] for e in errors).items():
        print(reason, count)
    if errors:
        raise SystemExit(1)

if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        main()
    except Exception as exc:
        stage,host,line = failure(exc,'Инициализация или сборка')
        summary(f'**Сбой: {stage}** — {reason(exc)} {host} (radar.py:{line})')
        raise SystemExit(1) from None
