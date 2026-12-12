"""Minsk Radar. Only reviewed events are copied to the public site."""
import argparse, datetime as dt, json, os, re, shutil, subprocess, tempfile, time
from pathlib import Path
from urllib.parse import urlsplit, urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from collections import Counter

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
        run = api('acts/deepmine~instagram-stories-scraper/runs?'+opts,
                  dict(usernames=list(sources),content='stories',maxAgeHours=24,resolveMediaUrls=True))['data']
        rid = run['id']
    if not re.fullmatch('[a-zA-Z0-9]+',rid):
        raise ValueError('Invalid Apify run ID')
    print('Apify run:',rid,flush=True)
    for _ in range(50):
        run = api('actor-runs/'+rid+'?waitForFinish=15')['data']
        if run['status']=='SUCCEEDED':
            if run['actId']!='lTVsitqJtpAbWy8ni':
                raise ValueError('Wrong actor')
            return api('datasets/'+run['defaultDatasetId']+'/items?clean=true&limit=1000')
        if run['status'] not in ('READY','RUNNING'):
            raise RuntimeError(run['status'])
        time.sleep(2)
    raise TimeoutError('Apify')

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None

def media(url, target):
    u = urlsplit(url)
    if u.scheme!='https' or not (u.hostname or '').endswith(('.cdninstagram.com','.fbcdn.net','.insnoop.com')) or u.port or u.username:
        raise ValueError('Unsupported media host')
    for attempt in range(3):
        try:
            with build_opener(NoRedirect()).open(url,timeout=25) as r:
                blob = r.read(32*1024*1024+1)
            break
        except HTTPError as exc:
            exc.close()
            if attempt == 2 or exc.code not in (408,500,502,503,504):
                raise
            time.sleep(2**attempt)
    if not blob or len(blob)>32*1024*1024:
        raise ValueError('Media size')
    target.write_bytes(blob)

def recognize(row):
    video = row.get('mediaType')=='video'
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        f = folder/'input'
        media(row['videoUrl' if video else 'imageUrl'], f)
        def run(*cmd):
            return subprocess.run(cmd,check=True,timeout=45,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL).stdout.decode()
        filters = ('fps=1/3:round=up,' if video else '')+'scale=900:-2,format=gray'
        run('ffmpeg','-nostdin','-protocol_whitelist','file','-threads','2','-i',str(f),
            '-vf',filters,'-frames:v','5' if video else '1',str(folder/'%d.png'))
        frames = sorted(folder.glob('*.png'))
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
    for r in rows:
        user = r.get('username','').lower()
        if user not in sources or r.get('kind')!='story':
            continue
        match = re.search(r'/stories/[^/]+/(\d+)',r.get('storyUrl') or '')
        sid = str(r.get('storyId') or (match and match[1]) or '')
        key = user+':'+(sid or str(r.get('takenAt')))
        if key in seen:
            continue
        try:
            posted = dt.datetime.fromisoformat(r['takenAt'].replace('Z','+00:00')).astimezone(TZ).date()
            text = ocr(r)
            draft = parse(text,posted)
            venue = sources[user]
            hits = [e['id'] for e in events if sid in e.get('stories',[]) or
                    (draft['start'] and e['start']==draft['start'] and venue==e['venue'])]
            results.append(dict(key=key,source=user,venue=venue,possibleDuplicates=hits,
                                text=text[:4000],**draft))
            seen.add(key)
        except HTTPError as exc:
            host = urlsplit(exc.url).hostname
            errors.append([user, f'HTTP {exc.code}', host, r.get('mediaType'), key])
        except Exception as exc:
            errors.append([user,type(exc).__name__])
    return results,errors

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action',choices=['build','collect'])
    if parser.parse_args().action=='build':
        return build()
    sources,seen = read('sources'),set(read('seen'))
    rows = collect(sources)
    items,errors = process(rows,sources,seen,read('events'))
    write(ROOT/'review.json',dict(total=len(rows),items=items,errors=errors))
    write(DATA/'seen.json',sorted(seen))
    print('Stories:',len(rows),'New:',len(items),'Errors:',len(errors))
    for reason,count in Counter(e[1] for e in errors).items():
        print(reason, count)
    if errors:
        raise SystemExit(1)

if __name__=='__main__':
    main()
