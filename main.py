import math
import shutil
import socket
import ssl
import subprocess
from functools import lru_cache
from http.client import HTTPException
from urllib.error import URLError

import asyncio
import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from statistics import median
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

TRADE = "https://www.pathofexile.com/api/trade2/"
NINJA = "https://poe.ninja/poe2/api/economy/exchange/current/overview?"
cache = {}
wait_until = {}
lock = asyncio.Lock()
AGENT = "ExileDeck/1.0.1 (Steam Deck; personal use)"
INDEX = 'https://poe.ninja/poe2/api/data/index-state'
_shutting_down = False


def _log(level, msg):
    try:
        import decky
        fn = getattr(getattr(decky, 'logger', None), level, None)
        if fn:
            fn(msg)
    except Exception:
        pass


@lru_cache(maxsize=1)
def tls_context():
    # Frozen Python builds may not locate the system trust store automatically.
    ctx = ssl.create_default_context()
    paths = ['/etc/ssl/certs/ca-certificates.crt', '/etc/ca-certificates/extracted/tls-ca-bundle.pem',
             '/etc/ssl/cert.pem', '/etc/ssl/certs/ca-bundle.crt']
    try:
        import certifi
        paths.insert(0, certifi.where())
    except (ImportError, OSError):
        pass
    seen = set()
    for path in paths:
        resolved = os.path.realpath(path)
        if resolved in seen or not os.path.isfile(resolved):
            continue
        try:
            ctx.load_verify_locations(cafile=resolved)
            seen.add(resolved)
        except OSError:
            continue
    return ctx


def stage_for(url):
    if url == INDEX:
        return 'League backup'
    if url.startswith(NINJA):
        return 'Currency'
    for prefix, label in [('data/leagues','Leagues'),('data/stats','Modifiers'),
                          ('data/items','Gem catalogue'),('data/static','Icons'),
                          ('search/','Search'),('fetch/','Listings')]:
        if url.startswith(TRADE+prefix):
            return label
    raise ValueError('Unsupported market address.')


def network_error(exc):
    reason = getattr(exc, 'reason', exc)
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "TLS certificate rejected. Check system date and time."
    if isinstance(reason, ssl.SSLError):
        return "TLS handshake failed."
    if isinstance(reason, socket.gaierror):
        return "DNS lookup failed."
    if isinstance(reason, TimeoutError):
        return "Request timed out."
    return f"Connection failed ({type(reason).__name__}, errno {getattr(reason, 'errno', '-')})."


def curl_fallback(req, label, issue):
    # Use SteamOS's own libraries if Decky's embedded network stack fails.
    env = os.environ.copy()
    for key in ('LD_LIBRARY_PATH','LD_PRELOAD','SSL_CERT_FILE','SSL_CERT_DIR','CURL_CA_BUNDLE'):
        env.pop(key, None)
    args = ['/usr/bin/curl', '-q', '--proto', '=https', '--silent', '--max-time', '12',
            '--connect-timeout', '5','--user-agent',AGENT, '-H','Accept: application/json',
            '-H','Content-Type: application/json','-H','Expect:','-i']
    if req.data is not None:
        args.extend(['--data-binary','@-'])
    try:
        proc = subprocess.run(args+[req.full_url], input=req.data, capture_output=True,
                              timeout=14, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError(f"{label} · {issue} System fallback unavailable.")
    if proc.returncode:
        raise ValueError(f"{label} · {issue} curl {proc.returncode}.")
    raw_out = proc.stdout
    code = None
    lines = []
    payload = raw_out
    while True:
        sep = b'\r\n\r\n' if b'\r\n\r\n' in payload else b'\n\n'
        head_bytes, found, rest = payload.partition(sep)
        if not found:
            raise ValueError(f"{label} · No HTTP status.")
        lines = head_bytes.decode('latin-1', errors='replace').splitlines()
        m = re.match(r'^HTTP/\S+\s+(\d{3})', lines[0] if lines else '')
        if not m:
            raise ValueError(f"{label} · No HTTP status.")
        code = int(m[1])
        payload = rest
        if not (100 <= code < 200):
            break
    headers = {}
    for line in lines[1:]:
        k, s, v = line.partition(':')
        if s:
            headers[k.strip().lower()] = v.strip()
    return code, payload, headers


# Trade limits per IP: (requests, window seconds, lock seconds when exceeded), read from GGG's headers on
# 2027-01-01. GGG changes them without notice, so every response replaces these starting values.
TRADE_RULES = {
    'Search': [(5, 10, 60), (15, 60, 300), (30, 300, 1800), (300, 21600, 3600)],
    'Listings': [(12, 4, 10), (16, 12, 300), (50, 300, 300), (1000, 21600, 1800)],
}
trade_rules = {}  # label -> rules from the latest response
trade_hits = {}  # (label, window) -> [[timestamp, sent by us], ...], oldest first
_rate_state_loaded = False


def _runtime_dir():
    base = os.getenv('DECKY_PLUGIN_RUNTIME_DIR') or '/tmp/exiledeck'
    try:
        os.makedirs(base, exist_ok=True)
    except OSError:
        pass
    return base


def _rate_file():
    return os.path.join(_runtime_dir(), 'rate_state.json')


def _save_rate_state():
    """Keep locks and request counts on disk, so a plugin restart does not forget them."""
    now = time.time()
    data = {host: until for host, until in wait_until.items() if until > now}
    data['hits'] = {f'{label}|{period}': hits for (label, period), hits in trade_hits.items()}
    data['rules'] = trade_rules
    try:
        path = _rate_file()
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(data, f)
        os.replace(path + '.tmp', path)
    except OSError:
        pass


def _valid_trade_group(label):
    base, sep, kind = label.partition('@')
    return base in TRADE_RULES and (not sep or bool(re.fullmatch(r'[a-z0-9_-]+', kind)))


def _load_rate_state():
    global _rate_state_loaded
    if _rate_state_loaded:
        return
    _rate_state_loaded = True
    try:
        with open(_rate_file(), 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    now = time.time()
    for host, until in data.items():
        if isinstance(until, (int, float)) and math.isfinite(until) and now < until:
            wait_until[host] = until
    saved_rules = data.get('rules')
    for label, rules in (saved_rules.items() if isinstance(saved_rules, dict) else ()):
        if (_valid_trade_group(label) and isinstance(rules, list) and rules
                and all(isinstance(r, list) and len(r) == 3 and all(type(v) is int for v in r)
                        and r[0] > 0 and r[1] > 0 and r[2] >= 0 for r in rules)):
            trade_rules[label] = [tuple(r) for r in rules]
    saved = data.get('hits')
    for key, hits in (saved.items() if isinstance(saved, dict) else ()):
        label, _, period = key.partition('|')
        if _valid_trade_group(label) and period.isdigit() and isinstance(hits, list):
            trade_hits[(label, int(period))] = [
                h for h in hits if isinstance(h, list) and len(h) == 2 and isinstance(h[0], (int, float))]


def wait_text(seconds):
    """'45s', or from 90 seconds on '30 min (18:51)' with the local time it ends."""
    if seconds < 90:
        return f"{max(1, math.ceil(seconds))}s"
    return f"{math.ceil(seconds / 60)} min ({time.strftime('%H:%M', time.localtime(time.time() + seconds))})"


def _recent_hits(label, period):
    """Requests still inside the window, with one second of margin for the trip to the server."""
    now = time.time()
    hits = trade_hits.setdefault((label, period), [])
    hits[:] = [[min(t, now), own] for t, own in hits if now - t < period + 1]
    return hits


TRADE_SEARCH_GAP = 1.0  # Minimum seconds between searches, including automatic retries.


def _trade_groups(label):
    return [label] + sorted(k for k in trade_rules if k.startswith(label + '@'))


def _group_delay(label):
    """Seconds until the next request fits into every window. The last free request stays unused."""
    now = time.time()
    delay = 0.0
    for most, period, lock_seconds in trade_rules.get(label) or TRADE_RULES.get(label, []):
        hits = _recent_hits(label, period)
        room = max(1, most - 1)
        if len(hits) < room:
            continue
        wait = hits[-room][0] + period + 1 - now
        ours = [t for t, own in hits if own]
        if len(ours) < len(hits):
            # The age of requests from other devices is unknown: never wait longer for them than a lock would take.
            wait = min(wait, hits[-1][0] + lock_seconds + 1 - now)
            if len(ours) >= room:
                wait = max(wait, ours[-room] + period + 1 - now)
        delay = max(delay, wait)
    return delay


def trade_delay(label):
    delay = max([0.0] + [_group_delay(group) for group in _trade_groups(label)])
    if label == 'Search':
        own = [t for (group, _), hits in trade_hits.items()
               if group == 'Search' or group.startswith('Search@')
               for t, mine in hits if mine]
        if own:
            delay = max(delay, max(own) + TRADE_SEARCH_GAP - time.time())
    return delay


def pace_trade(label):
    """Wait briefly, or refuse the request, before it would exceed a trade limit."""
    delay = trade_delay(label)
    if label == 'Search':
        # Do not spend a search when its listings cannot be loaded afterwards.
        listings = trade_delay('Listings')
        if listings > 2.5:
            delay = max(delay, listings)
    if delay > 2.5:
        raise ValueError(f"ExileDeck pause · Trade limit almost reached. Retry in {wait_text(delay)}.")
    if delay > 0:
        time.sleep(delay)
    for group in _trade_groups(label):
        periods = {period for _, period, _ in trade_rules.get(group) or TRADE_RULES.get(group, [])}
        for period in sorted(periods):
            _recent_hits(group, period).append([time.time(), 1])
    _save_rate_state()


def _trade_rule_kinds(norm):
    kinds = {'ip'}
    for kind in str(norm.get('x-rate-limit-rules', '')).lower().split(','):
        kind = kind.strip()
        if re.fullmatch(r'[a-z0-9_-]+', kind):
            kinds.add(kind)
    for key in norm:
        m = re.fullmatch(r'x-rate-limit-([a-z0-9_-]+)-state', key)
        if m:
            kinds.add(m.group(1))
    return sorted(kinds)


def update_ggg_limits(label, headers):
    """Take over all of GGG's current limits (IP, account, client) and their request counts."""
    norm = {k.lower(): v for k, v in (headers or {}).items()}
    for kind in _trade_rule_kinds(norm):
        state_header = norm.get(f'x-rate-limit-{kind}-state', '')
        if not state_header:
            continue
        states = []
        for state in str(state_header).split(','):
            try:
                count, period, active = (int(x) for x in state.split(':'))
            except ValueError:
                continue
            states.append((count, period, active))
            if active > 0:
                wait_until['Trade'] = max(wait_until.get('Trade', 0), time.time() + active + 1)
        if label not in TRADE_RULES:
            continue
        limits = str(norm.get(f'x-rate-limit-{kind}', '')).split(',')
        rules, counts = [], []
        by_period = {period: count for count, period, _ in states}
        try:
            for rule in limits:
                most, period, lock_seconds = (int(x) for x in rule.split(':'))
                if most <= 0 or period <= 0 or lock_seconds < 0 or period not in by_period:
                    raise ValueError('Invalid rate-limit rule.')
                rules.append((most, period, lock_seconds))
                counts.append(by_period[period])
        except ValueError:
            continue
        group = label if kind == 'ip' else f'{label}@{kind}'
        trade_rules[group] = rules
        for (_, period, _), count in zip(rules, counts):
            hits = _recent_hits(group, period)
            if count < len(hits):
                del hits[:len(hits) - count]
            else:
                hits += [[time.time(), 0] for _ in range(count - len(hits))]


def retry_after_seconds(headers):
    retry = next((v for k, v in (headers or {}).items() if k.lower() == 'retry-after'), None)
    if retry is not None:
        try:
            value = float(str(retry).strip())
            if math.isfinite(value) and value >= 0:
                return max(1, math.ceil(value))
        except ValueError:
            try:
                date = parsedate_to_datetime(str(retry))
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                return max(1, math.ceil(date.timestamp() - time.time()))
            except (TypeError, ValueError, OverflowError):
                pass
    return 60


def _disk_cache_path(label, url):
    if label not in ('Leagues', 'Modifiers', 'Gem catalogue', 'Icons'):
        return None
    safe = re.sub(r'[^a-z0-9_-]', '_', label.lower())
    folder = os.path.join(_runtime_dir(), 'cache')
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        return None
    return os.path.join(folder, f'{safe}.json')


def _read_disk_cache(label, url, ttl):
    path = _disk_cache_path(label, url)
    if not path or not os.path.isfile(path):
        return None
    try:
        if time.time() - os.path.getmtime(path) > ttl:
            return None
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_disk_cache(label, url, data):
    path = _disk_cache_path(label, url)
    if not path:
        return
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f)
    except OSError:
        pass


_PLUGIN_VER = None
last_error_report = {}
_last_http_diag = {}


def _plugin_version():
    global _PLUGIN_VER
    if _PLUGIN_VER is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'package.json'), 'r', encoding='utf-8') as f:
                _PLUGIN_VER = str(json.load(f).get('version') or 'unknown')
        except Exception:
            _PLUGIN_VER = 'unknown'
    return _PLUGIN_VER


def _log_dir():
    d = os.environ.get('DECKY_PLUGIN_LOG_DIR') or _runtime_dir()
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return d


def _format_error_report(rep):
    if not rep:
        return ''
    steps = rep.get('recovery_steps') or []
    lines = [
        f"ExileDeck v{rep.get('version', 'unknown')} · {rep.get('timestamp', '')}",
        f"Action: {rep.get('action', '')} · League: {rep.get('league', '')}",
        f"Error: {rep.get('error', '')}",
        f"HTTP: {rep.get('http_status') or 'none'}",
        f"API response: {rep.get('api_body') or '(none)'}",
        f"Recovery: {'; '.join(steps) if steps else '(none)'}",
        f"Query JSON: {rep.get('query_json') or '(none)'}",
        "--- Copied item text (first 40 lines) ---",
        rep.get('item_text') or '(empty)',
    ]
    return '\n'.join(lines)


def _record_error_report(action, raw, league, err_msg):
    global last_error_report
    item_lines = (raw or '').replace('\r', '').splitlines()[:40]
    rep = dict(
        version=_plugin_version(),
        timestamp=time.strftime('%Y-%m-%d %H:%M:%S'),
        action=str(action or ''),
        league=str(league or ''),
        error=str(err_msg or ''),
        http_status=_last_http_diag.get('http_status'),
        api_body=_last_http_diag.get('api_body', ''),
        query_json=_last_http_diag.get('query_json', ''),
        recovery_steps=list(_last_http_diag.get('recovery_steps') or []),
        item_text='\n'.join(item_lines),
    )
    log_path = os.path.join(_log_dir(), 'last_error_report.txt')
    rep['log_path'] = log_path
    last_error_report = rep
    try:
        with open(log_path, 'w', encoding='utf-8') as f:
            f.write(_format_error_report(rep) + '\n')
    except OSError:
        pass
    return rep


def request(url, body=None, ttl=300):
    _load_rate_state()
    label = stage_for(url)
    host = 'poe.ninja' if url.startswith('https://poe.ninja/') else 'Trade'
    key = (url, json.dumps(body))
    now = time.monotonic()
    if key in cache and cache[key][0] > now:
        return cache[key][1]
    if body is None and ttl >= 3600:
        disk_hit = _read_disk_cache(label, url, ttl)
        if disk_hit is not None:
            cache[key] = (now + ttl, disk_hit)
            return disk_hit
    site = 'Trade site' if host == 'Trade' else host
    remaining = wait_until.get(host, 0) - time.time()
    if remaining > 0:
        raise ValueError(f"{site} lock · Too many requests. Retry in {wait_text(remaining)}.")
    if label in TRADE_RULES:
        pace_trade(label)
    if label=="Search":
        if body is not None:
            _last_http_diag['url'] = url
            _last_http_diag['query_json'] = json.dumps(body, ensure_ascii=False)[:1600]
    req = Request(url, data=json.dumps(body).encode() if body else None,
                  headers={"User-Agent": AGENT, "Content-Type": "application/json",
                           "Accept": "application/json"})
    headers = {}
    try:
        with urlopen(req, timeout=10, context=tls_context()) as response:
            code, payload = response.status, response.read()
            headers = dict(response.headers.items()) if getattr(response, 'headers', None) else {}
    except HTTPError as e:
        code = e.code
        try:
            payload = e.read(4096) or b''
        except Exception:
            payload = b''
        headers = dict(e.headers.items()) if getattr(e, 'headers', None) else {}
        e.close()
    except (URLError, OSError, HTTPException) as e:
        code, payload, headers = curl_fallback(req, label, network_error(e))
    if host == 'Trade':
        update_ggg_limits(label, headers)
        if label in TRADE_RULES or wait_until.get('Trade', 0) > time.time():
            _save_rate_state()
    if code == 429:
        _last_http_diag['http_status'] = 429
        _last_http_diag['api_body'] = payload.decode('utf-8', 'replace')[:1200] if payload else ''
        # A shorter or missing Retry-After must never cut short a lock announced by another header.
        wait_until[host] = max(wait_until.get(host, 0), time.time() + retry_after_seconds(headers))
        delay = wait_until[host] - time.time()
        _save_rate_state()
        raise ValueError(f"{site} lock · HTTP 429 on {label}, too many requests. Retry in {wait_text(delay)}.")
    if code != 200:
        _last_http_diag['http_status'] = code
        _last_http_diag['api_body'] = payload.decode('utf-8', 'replace')[:1200] if payload else ''
        api_msg = ''
        if payload:
            try:
                err_obj = json.loads(payload.decode('utf-8', 'replace'))
                if isinstance(err_obj, dict):
                    err_inner = err_obj.get('error')
                    if isinstance(err_inner, dict) and err_inner.get('message'):
                        api_msg = str(err_inner['message']).strip()
                    elif isinstance(err_inner, str) and err_inner.strip():
                        api_msg = err_inner.strip()
            except Exception:
                pass
        if code == 400:
            _log('warning', f"ExileDeck HTTP 400 on {label} ({url}): {api_msg or payload[:200]!r} body={json.dumps(body)[:400] if body else ''}")
        hint = {403:'Access denied by service.',401:'Authentication required.',
                400:'Check league and item filters.',404:'Endpoint or league not found.'}
        detail = (api_msg[:120] + '.') if (code == 400 and api_msg) else hint.get(code, 'Service unavailable.')
        raise ValueError(f"{label} · HTTP {code}. {detail}")
    try:
        data = json.loads(payload)
    except (ValueError,UnicodeError):
        raise ValueError(f"{label} · Expected JSON. Check Wi-Fi sign-in or service status.")
    field, expected = ('core',dict) if label=='Currency' else (
        'economyLeagues' if label=='League backup' else 'result',list)
    if not isinstance(data,dict) or not isinstance(data.get(field),expected):
        raise ValueError(f"{label} · Unexpected response ({field}).")
    if label=='Search' and data['result'] and not isinstance(data.get('id'),str):
        raise ValueError("Search · Missing query ID.")
    if len(cache) >= 80:
        cache.pop(next(iter(cache)))
    cache[key] = (time.monotonic() + ttl, data)
    if body is None and ttl >= 3600:
        _write_disk_cache(label, url, data)
    return data


# Last-resort names from Trade at packaging time. No prices are bundled.
BUNDLED = ['Conquerors of Wraeclast', 'HC Conquerors of Wraeclast', 'Standard', 'Hardcore']
league_state = {}


def league_info():
    if time.monotonic() < league_state.get('expires',0):
        return league_state['value']
    try:
        rows=request(TRADE+'data/leagues', ttl=3600)['result']
        names=[x['id'] for x in rows if isinstance(x,dict) and x.get('realm')=='poe2' and x.get('id')]
        if not names:
            raise ValueError('Leagues · Empty Trade list.')
        result=dict(leagues=names)
    except ValueError as original:
        try:
            rows=request(INDEX,ttl=600)['economyLeagues']
            names=[x['name'] for x in rows if isinstance(x,dict) and not x.get('isPrivate')
                   and x.get('name') and (x.get('indexed') or x.get('name') in BUNDLED)]
            if not names:
                raise ValueError("Empty backup list.")
            result=dict(leagues=names,warning=f"Using poe.ninja leagues. {original}")
        except ValueError:
            result=dict(leagues=BUNDLED,warning=f"Bundled leagues. Verify selection. {original}")
    league_state.update(value=result,expires=time.monotonic()+(60 if 'warning' in result else 3600))
    return result


def leagues():
    return league_info()['leagues']


def diagnostics(league):
    league_state.clear()
    rows=[]
    for label, url in [('Leagues',TRADE+'data/leagues'),('Modifiers',TRADE+'data/stats'),('poe.ninja',INDEX)]:
        try:
            cache.pop((url,'null'),None)
            request(url,ttl=86400 if label=='Modifiers' else 3600)
            rows.append(label+' · OK')
        except ValueError as e:
            rows.append(str(e))
    info = league_info()
    choices = info['leagues']
    try:
        sample=dict(name='Gold Ring',base='Gold Ring',rarity='Rare',mods=[])
        price(sample,league if league in choices else choices[0],[])
        rows.append('Search + listings · OK')
    except ValueError as e:
        rows.append(str(e))
    return dict(rows=rows,source='Connection test · sample Gold Ring',**info)

def xread(display):
    """Read a small UTF8_STRING selection from XWayland using SteamOS libX11."""
    import ctypes as c
    x = c.CDLL('libX11.so.6')
    P, U, I = c.c_void_p, c.c_ulong, c.c_int

    def bind(name, result, *args):
        f = getattr(x, name)
        f.restype, f.argtypes = result, args
        return f

    d = bind('XOpenDisplay', P, c.c_char_p)(display.encode())
    if not d:
        return ''
    try:
        root = bind('XDefaultRootWindow', U, P)(d)
        w = bind('XCreateSimpleWindow', U, P,U,I,I,I,I,I,U,U)(d,root,0,0,1,1,0,0,0)
        atom = bind('XInternAtom', U, P,c.c_char_p,I)
        clip, utf, prop = [atom(d,a,0) for a in (b'CLIPBOARD',b'UTF8_STRING',b'EXILEDECK')]
        bind('XConvertSelection', I, P,U,U,U,U,U)(d,clip,utf,prop,w,0)
        event = (c.c_long*24)()
        check = bind('XCheckTypedEvent', I, P,I,P)
        for _ in range(40):
            if check(d,31,event):  # SelectionNotify
                kind,fmt,n,left,ptr = U(),I(),U(),U(),P()
                get = bind('XGetWindowProperty', I, P,U,U,c.c_long,c.c_long,I,U,P,P,P,P,P)
                status = get(d,w,prop,0,4000,1,utf,*map(c.byref,(kind,fmt,n,left,ptr)))
                if ptr.value:
                    try:
                        if not status and kind.value==utf and fmt.value==8 and not left.value:
                            return c.string_at(ptr,n.value).decode(errors='replace')
                    finally:
                        bind('XFree',I,P)(ptr)
                break
            time.sleep(.015)
    finally:
        bind('XCloseDisplay',I,P)(d)
    return ''


HOTKEYS = {
    'F9': 0xffc6,
    'F10': 0xffc7,
    'F11': 0xffc8,
    'F7': 0xffc4,
    'F6': 0xffc3,
    'F8': 0xffc5,
}
active_hotkey = 'F9'
active_rune_hotkey = 'F10'
CHAT_HOTKEYS = {'F5': 0xffc2, **HOTKEYS}
# GGG's macro rules allow one fixed action per manual key press; a single chat command counts as one.
# https://www.pathofexile.com/developer/docs/index#policy
CHAT_COMMANDS = ('/hideout', '/exit', '/leave', '/guild', '/remaining', '/reset_xp')
CHAT_SETTLE_SECONDS = .08  # after opening the chat and again before sending
CHAT_ENTER_HOLD = .05  # longer than one frame at 30 fps, so the game cannot miss Enter
active_chat_hotkeys = {}  # command -> key; empty means all commands are off
NO_ITEM_COPIED = (
    'No item copied. If your stash or a shop (Ange) is open, the game sends the copy to its search box. '
    'Close it and check the item from your inventory.')


def _clean_env():
    env = os.environ.copy()
    for k in ('LD_LIBRARY_PATH', 'LD_PRELOAD', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'CURL_CA_BUNDLE'):
        env.pop(k, None)
    if not env.get('XDG_RUNTIME_DIR') and os.path.isdir('/run/user/1000'):
        env['XDG_RUNTIME_DIR'] = '/run/user/1000'
    return env


def find_gamescope_node(env):
    try:
        proc = subprocess.run(['/usr/bin/pw-dump'], capture_output=True, timeout=2, env=env)
        if proc.returncode != 0 or not proc.stdout:
            return None
        objs = json.loads(proc.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    fallback = None
    for obj in objs:
        if not isinstance(obj, dict) or obj.get('type') != 'PipeWire:Interface:Node':
            continue
        props = (obj.get('info') or {}).get('props') or {}
        name = str(props.get('node.name') or '').lower()
        mclass = str(props.get('media.class') or '')
        if 'gamescope' in name and 'Video' in mclass:
            return str(obj.get('id'))
        if 'gamescope' in name and fallback is None:
            fallback = str(obj.get('id'))
    return fallback


def capture_pipewire(fmt='jpg'):
    """Capture one frame directly from Gamescope's PipeWire stream without saving a Steam screenshot."""
    env = _clean_env()
    gst = '/usr/bin/gst-launch-1.0'
    if not os.path.isfile(gst):
        return b''
    out_dir = os.path.join(os.getenv('DECKY_PLUGIN_RUNTIME_DIR') or '/tmp/exiledeck', 'cap')
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError:
        return b''
    ext = 'png' if fmt == 'png' else 'jpg'
    magic = b'\x89PNG' if fmt == 'png' else b'\xff\xd8'
    enc = ['pngenc'] if fmt == 'png' else ['jpegenc', 'quality=92']
    out_path = os.path.join(out_dir, f'cap_{os.getpid()}.{ext}')
    node_id = find_gamescope_node(env)
    src = ['pipewiresrc', f'path={node_id}', 'num-buffers=1'] if node_id else ['pipewiresrc', 'num-buffers=1']
    args = [gst, '-q', *src, '!', 'videoconvert', '!', *enc, '!', 'filesink', f'location={out_path}']
    try:
        proc = subprocess.run(args, capture_output=True, timeout=4, env=env)
        if proc.returncode == 0 and os.path.isfile(out_path) and 0 < os.path.getsize(out_path) < 20 * 1024 * 1024:
            with open(out_path, 'rb') as f:
                data = f.read()
            if data.startswith(magic):
                return data
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        try:
            if os.path.exists(out_path):
                os.unlink(out_path)
        except OSError:
            pass
    return b''


def capture_x11(display_name):
    """Fallback single-frame capture from the focused PoE 2 XWayland window as an in-memory BMP."""
    import ctypes as c
    import struct
    try:
        x = c.CDLL('libX11.so.6')
    except OSError:
        return b''
    P, U, I = c.c_void_p, c.c_ulong, c.c_int

    def bind(fn, res, *args):
        f = getattr(x, fn)
        f.restype, f.argtypes = res, args
        return f

    class WinAttr(c.Structure):
        _fields_ = [
            ('x', I), ('y', I), ('width', I), ('height', I), ('border_width', I), ('depth', I),
            ('visual', P), ('root', U), ('cls', I), ('bit_gravity', I), ('win_gravity', I),
            ('backing_store', I), ('backing_planes', U), ('backing_pixel', U), ('save_under', I),
            ('colormap', U), ('map_installed', I), ('map_state', I), ('all_event_masks', c.c_long),
            ('your_event_mask', c.c_long), ('do_not_propagate_mask', c.c_long), ('override_redirect', I),
            ('screen', P),
        ]

    class XImage(c.Structure):
        _fields_ = [
            ('width', I), ('height', I), ('xoffset', I), ('format', I), ('data', c.c_char_p),
            ('byte_order', I), ('bitmap_unit', I), ('bitmap_bit_order', I), ('bitmap_pad', I),
            ('depth', I), ('bytes_per_line', I), ('bits_per_pixel', I),
            ('red_mask', U), ('green_mask', U), ('blue_mask', U),
        ]

    d = bind('XOpenDisplay', P, c.c_char_p)((display_name or ':0').encode())
    if not d:
        return b''
    img_ptr = None
    try:
        w, mode = U(), I()
        bind('XGetInputFocus', I, P, P, P)(d, c.byref(w), c.byref(mode))
        target = w.value if w.value > 1 else bind('XDefaultRootWindow', U, P)(d)
        attr = WinAttr()
        if not bind('XGetWindowAttributes', I, P, U, P)(d, target, c.byref(attr)):
            return b''
        width, height = attr.width, attr.height
        if width < 320 or height < 200 or width > 4096 or height > 2160:
            return b''
        img_ptr = bind('XGetImage', c.POINTER(XImage), P, U, I, I, U, U, U, I)(
            d, target, 0, 0, width, height, 0xFFFFFFFF, 2
        )
        if not img_ptr:
            return b''
        img = img_ptr.contents
        bpp = img.bits_per_pixel // 8
        if bpp < 3 or not img.data:
            return b''
        raw = c.string_at(img.data, img.bytes_per_line * height)
        # Reject all-black frames (Vulkan direct scanout without X11 backing pixmap).
        step = max(bpp, len(raw) // 256)
        if not any(raw[i] for i in range(0, len(raw), step)):
            return b''
        row_bytes = width * 3
        pad = (4 - (row_bytes % 4)) % 4
        stride = row_bytes + pad
        pixel_size = stride * height
        header = struct.pack('<2sIHHI', b'BM', 54 + pixel_size, 0, 0, 54)
        dib = struct.pack('<IIIHHIIIIII', 40, width, -height, 1, 24, 0, pixel_size, 2835, 2835, 0, 0)
        out = bytearray(header)
        out.extend(dib)
        pad_bytes = b'\x00' * pad
        for y in range(height):
            off = y * img.bytes_per_line
            if bpp == 4:
                row = raw[off:off + width * 4]
                line = bytearray(row_bytes)
                line[0::3] = row[0::4]
                line[1::3] = row[1::4]
                line[2::3] = row[2::4]
                out.extend(line)
            else:
                out.extend(raw[off:off + row_bytes])
            if pad:
                out.extend(pad_bytes)
        return bytes(out)
    except Exception:
        return b''
    finally:
        if img_ptr:
            try:
                bind('XDestroyImage', I, P)(img_ptr)
            except Exception:
                pass
        bind('XCloseDisplay', I, P)(d)


def capture_frame(display_name=None):
    data = capture_pipewire('jpg')
    if data:
        return data
    for disp in dict.fromkeys([display_name, os.getenv('DISPLAY', ':0'), ':1', ':0']):
        if not disp:
            continue
        data = capture_x11(disp)
        if data:
            return data
    return b''


class Hotkey:
    """Observe configured item (F9), Runeshape (F10) and chat command hotkeys on one XWayland display."""
    def __init__(self, name):
        import ctypes as c
        self.name = name
        self.c = c
        self.x = x = c.CDLL("libX11.so.6")
        self.xt = xt = c.CDLL("libXtst.so.6")
        p,u,i = c.c_void_p,c.c_ulong,c.c_int
        for lib,fn,ret,args in [
            (x,'XOpenDisplay',p,[c.c_char_p]),(x,'XCloseDisplay',i,[p]),
            (x,'XConnectionNumber',i,[p]),
            (x,'XKeysymToKeycode',c.c_ubyte,[p,u]),(x,'XkbKeycodeToKeysym',u,[p,c.c_ubyte,c.c_uint,c.c_uint]),(x,'XQueryKeymap',i,[p,p]),
            (x,'XGetInputFocus',i,[p,p,p]),(x,'XFetchName',i,[p,u,p]),
            (x,'XFree',i,[p]),(x,'XFlush',i,[p]),
            (x,'XDefaultScreen',i,[p]),(x,'XDisplayWidth',i,[p,i]),(x,'XDisplayHeight',i,[p,i]),
            (x,'XDefaultRootWindow',u,[p]),
            (x,'XQueryPointer',i,[p,u,p,p,p,p,p,p,p]),
            (xt,'XTestFakeKeyEvent',i,[p,c.c_uint,i,u])]:
            f=getattr(lib,fn)
            f.restype, f.argtypes=ret,args
        self.d=x.XOpenDisplay(name.encode())
        if not self.d:
            raise OSError("No X display")
        self.bound_name=''
        self.bound_rune=''
        self.bound_chat=None
        self.keys=[0,0,0,0]
        self.rune_key=0
        self.down=False
        self.rune_down=False
        self.sync_key()

    def sync_key(self):
        if self.bound_name!=active_hotkey:
            sym=HOTKEYS.get(active_hotkey,HOTKEYS['F9'])
            self.keys=[self.x.XKeysymToKeycode(self.d,k) for k in (sym,0xffe3,0xffe9,0x63)]
            self.bound_name=active_hotkey
            self.down=False
        if self.bound_rune!=active_rune_hotkey:
            sym=HOTKEYS.get(active_rune_hotkey)
            self.rune_key=self.x.XKeysymToKeycode(self.d,sym) if sym else 0
            self.bound_rune=active_rune_hotkey
            self.rune_down=False
        if self.bound_chat!=active_chat_hotkeys:
            self.bound_chat=dict(active_chat_hotkeys)
            codes={cmd:self.x.XKeysymToKeycode(self.d,CHAT_HOTKEYS[key]) for cmd,key in self.bound_chat.items()}
            self.chat_keys={cmd:code for cmd,code in codes.items() if code}
            self.chat_down=set()

    def focused(self):
        c=self.c
        w,mode,title=c.c_ulong(),c.c_int(),c.c_void_p()
        self.x.XGetInputFocus(self.d,c.byref(w),c.byref(mode))
        if w.value<=1 or not self.x.XFetchName(self.d,w,c.byref(title)) or not title.value:
            return False
        try:
            return c.string_at(title).strip().lower()==b'path of exile 2'
        finally:
            self.x.XFree(title)

    def poll(self):
        self.sync_key()
        buf=(self.c.c_ubyte*32)()
        self.x.XQueryKeymap(self.d,buf)
        def held(k):
            return bool(k and (buf[k//8] & (1<<(k%8))))
        down=held(self.keys[0])
        edge=down and not self.down
        self.down=down
        rdown=held(self.rune_key)
        redge=rdown and not self.rune_down
        self.rune_down=rdown
        chat_down={cmd for cmd,code in self.chat_keys.items() if held(code)}
        chat_edge=chat_down-self.chat_down
        self.chat_down=chat_down
        if edge and all(self.keys) and not any(map(held,self.keys[1:])):
            return 'item'
        if redge and self.rune_key and self.rune_key!=self.keys[0] and not any(map(held,self.keys[1:])):
            return 'rune'
        if chat_edge and not any(map(held,self.keys[1:])):
            return next(cmd for cmd in CHAT_COMMANDS if cmd in chat_edge)
        return None

    def sync_edges(self):
        """Record which hotkeys are held without reporting a press (used after a polling gap)."""
        self.sync_key()
        buf=(self.c.c_ubyte*32)()
        self.x.XQueryKeymap(self.d,buf)
        def held(k):
            return bool(k and (buf[k//8] & (1<<(k%8))))
        self.down=held(self.keys[0])
        self.rune_down=held(self.rune_key)
        self.chat_down={cmd for cmd,code in self.chat_keys.items() if held(code)}

    def chat_strokes(self, text):
        """(keycode, needs Shift) per character in the active layout, or None if one cannot be typed."""
        strokes=[]
        for ch in text:
            code=self.x.XKeysymToKeycode(self.d,ord(ch))
            level=next((n for n in (0,1) if code and self.x.XkbKeycodeToKeysym(self.d,code,0,n)==ord(ch)),None)
            if level is None:
                return None
            strokes.append((code,level==1))
        return strokes

    def tap(self, code, shift=0, hold=.01):
        try:
            if shift:
                self.xt.XTestFakeKeyEvent(self.d,shift,1,0)
            self.xt.XTestFakeKeyEvent(self.d,code,1,0)
            self.x.XFlush(self.d)
            time.sleep(hold)
        finally:
            self.xt.XTestFakeKeyEvent(self.d,code,0,0)
            if shift:
                self.xt.XTestFakeKeyEvent(self.d,shift,0,0)
            self.x.XFlush(self.d)
        time.sleep(.01)

    def send_chat(self, command, trigger_key):
        """Open the chat, type one known command and send it. False if it was not sent."""
        if command not in CHAT_COMMANDS:
            return False
        strokes=self.chat_strokes(command)
        enter=self.x.XKeysymToKeycode(self.d,0xff0d)
        shift=self.x.XKeysymToKeycode(self.d,0xffe1)
        if not strokes or not enter or not shift:
            return False
        buf=(self.c.c_ubyte*32)()
        def held(k):
            return bool(k and (buf[k//8] & (1<<(k%8))))
        for _ in range(8):
            self.x.XQueryKeymap(self.d,buf)
            if not held(trigger_key):
                break
            time.sleep(.015)
        # A held modifier would garble the command, and a garbled command is a public chat message.
        if any(map(held,(shift,self.keys[1],self.keys[2]))) or not self.focused():
            return False
        self.tap(enter,hold=CHAT_ENTER_HOLD)
        time.sleep(CHAT_SETTLE_SECONDS)
        for code,shifted in strokes:
            if not self.focused():
                return False
            self.tap(code,shift if shifted else 0)
        time.sleep(CHAT_SETTLE_SECONDS)
        if not self.focused():
            return False
        # Never press Enter again as a retry: if the first one worked, it would reopen the chat.
        self.tap(enter,hold=CHAT_ENTER_HOLD)
        return True

    def pointer_norm(self):
        c = self.c
        try:
            scr = self.x.XDefaultScreen(self.d)
            w = self.x.XDisplayWidth(self.d, scr) or 1280
            h = self.x.XDisplayHeight(self.d, scr) or 800
            root_w, child_w = c.c_ulong(), c.c_ulong()
            rx, ry, wx, wy = c.c_int(), c.c_int(), c.c_int(), c.c_int()
            mask = c.c_uint()
            if self.x.XQueryPointer(self.d, self.x.XDefaultRootWindow(self.d),
                                    c.byref(root_w), c.byref(child_w),
                                    c.byref(rx), c.byref(ry), c.byref(wx), c.byref(wy), c.byref(mask)):
                return (max(0.0, min(1.0, rx.value / float(w))), max(0.0, min(1.0, ry.value / float(h))))
        except Exception:
            pass
        return (0.5, 0.5)

    def scan(self, trigger_key=None, max_wait=60):
        # Wait for an ownership event, without sampling clipboard contents.
        c=self.c
        fixes=c.CDLL("libXfixes.so.3")
        base,err=c.c_int(),c.c_int()
        fixes.XFixesQueryExtension.argtypes=[c.c_void_p,c.c_void_p,c.c_void_p]
        if not fixes.XFixesQueryExtension(self.d,c.byref(base),c.byref(err)):
            return ''
        self.x.XDefaultRootWindow.argtypes=[c.c_void_p]
        self.x.XDefaultRootWindow.restype=c.c_ulong
        self.x.XInternAtom.argtypes=[c.c_void_p,c.c_char_p,c.c_int]
        self.x.XInternAtom.restype=c.c_ulong
        args=(self.d,self.x.XDefaultRootWindow(self.d),self.x.XInternAtom(self.d,b"CLIPBOARD",0))
        fixes.XFixesSelectSelectionInput.argtypes=[c.c_void_p,c.c_ulong,c.c_ulong,c.c_ulong]
        self.x.XCheckTypedEvent.argtypes=[c.c_void_p,c.c_int,c.c_void_p]
        event=(c.c_long*24)()
        while self.x.XCheckTypedEvent(self.d,base.value,event):
            pass
        # Wait briefly for the trigger key to release so it does not collide with Ctrl+Alt+C.
        buf=(c.c_ubyte*32)()
        trig=trigger_key if trigger_key is not None else self.keys[0]
        for _ in range(8):
            self.x.XQueryKeymap(self.d,buf)
            if not (buf[trig//8] & (1<<(trig%8))):
                break
            time.sleep(.015)
        if not self.focused():
            return ''
        fixes.XFixesSelectSelectionInput(*args,1)
        ctrl,alt,ckey=self.keys[1],self.keys[2],self.keys[3]
        # Ctrl and Alt go down first and are flushed on their own, so the game never
        # sees a bare 'C'. A bare letter typed while the stash or a shop is open lands
        # in its search box. C is released before the modifiers for the same reason.
        try:
            self.xt.XTestFakeKeyEvent(self.d,ctrl,1,0)
            self.xt.XTestFakeKeyEvent(self.d,alt,1,0)
            self.x.XFlush(self.d)
            time.sleep(.04)
            self.xt.XTestFakeKeyEvent(self.d,ckey,1,0)
            self.x.XFlush(self.d)
            time.sleep(.03)
            self.xt.XTestFakeKeyEvent(self.d,ckey,0,0)
            self.x.XFlush(self.d)
            time.sleep(.02)
        finally:
            self.xt.XTestFakeKeyEvent(self.d,ckey,0,0)
            self.xt.XTestFakeKeyEvent(self.d,alt,0,0)
            self.xt.XTestFakeKeyEvent(self.d,ctrl,0,0)
            self.x.XFlush(self.d)
        try:
            for _ in range(max_wait):
                time.sleep(.015)
                if self.x.XCheckTypedEvent(self.d,base.value,event):
                    raw=xread(self.name)
                    return raw if valid(raw) else ''
            return ''
        finally:
            fixes.XFixesSelectSelectionInput(*args,0)
            self.x.XFlush(self.d)

    def close(self):
        d, self.d = self.d, None
        if not d:
            return
        try:
            import select
            fd = self.x.XConnectionNumber(d)
            if fd >= 0:
                poller = select.poll()
                poller.register(fd, select.POLLERR | select.POLLHUP | select.POLLNVAL)
                if poller.poll(0):
                    return
            self.x.XCloseDisplay(d)
        except Exception:
            pass


UI_BUSY_TIMEOUT = 60.0
DISMISS_GUARD_SECONDS = 0.35


def overlay_open(plugin):
    """True while the price-check modal (reported by the frontend) or a backend overlay panel is shown."""
    return bool(getattr(plugin, 'modal_open', False) or getattr(plugin, 'panel', None))


def ui_busy(plugin, now=None):
    """True while a price check or Runeshape scan is still in progress (loading, nothing shown yet)."""
    gen = getattr(plugin, 'busy_generation', None)
    if gen is None or gen != getattr(plugin, 'ui_generation', 0):
        return False
    now = time.monotonic() if now is None else now
    return now < getattr(plugin, 'busy_until', 0.0)


def ui_active(plugin, now=None):
    """True while any ExileDeck UI is visible (modal, quote/Runeshape/warning panel) or a check is loading."""
    return overlay_open(plugin) or ui_busy(plugin, now)


def ui_current(plugin, generation):
    """False when the work started at generation was dismissed by a later hotkey press."""
    return generation is None or generation == getattr(plugin, 'ui_generation', 0)


def hotkey_action(hit, is_overlay_open, game_focused):
    """Decide what a hotkey press does: close an open overlay, start a scan, or nothing."""
    if not hit:
        return None
    if is_overlay_open:
        return 'close'
    if game_focused:
        return hit
    return None


def chat_allowed(plugin, game_focused):
    """Chat commands never close our UI; they wait until no modal is open and no check is running."""
    return bool(game_focused and not getattr(plugin, 'modal_open', False) and not ui_busy(plugin))


def hotkey_guarded(action, dismissed_at, now):
    """Swallow a duplicate edge right after a dismissal so it cannot start a new search."""
    if action in ('item', 'rune') and dismissed_at is not None and now - dismissed_at < DISMISS_GUARD_SECONDS:
        return None
    return action


def poe2_running():
    """Lightweight /proc scan so the hotkey watcher stays idle when PoE 2 is closed."""
    if not os.path.isdir('/proc'):
        return True
    try:
        entries = os.listdir('/proc')
    except OSError:
        return True
    for name in entries:
        if not name.isdigit():
            continue
        try:
            with open(f'/proc/{name}/cmdline', 'rb') as f:
                cmd = f.read(512)
            if b'pathofexile' in cmd.lower():
                return True
        except OSError:
            continue
    return False


IDLE_RELEASE_SECONDS = 120
_last_activity = time.monotonic()


def touch_activity():
    global _last_activity
    _last_activity = time.monotonic()


def release_idle_memory(now=None):
    """Drop cached market data and icon copies after a quiet spell; they reload from disk on demand."""
    now = time.monotonic() if now is None else now
    if now - _last_activity < IDLE_RELEASE_SECONDS:
        return False
    released = bool(cache) or bool(ICON_DATA)
    cache.clear()
    ICON_DATA.clear()
    if released:
        import gc
        gc.collect()
        try:
            import ctypes
            ctypes.CDLL('libc.so.6').malloc_trim(0)
        except (OSError, AttributeError):
            pass
    return released


async def watch(plugin):
    import decky
    displays={}
    retry=0.0
    running=False
    next_proc_check=0.0
    next_focus_check=0.0
    focused_now=False
    polling=False
    stop=getattr(plugin,'_stop',None)

    async def wait_step(sec):
        if not stop:
            await asyncio.sleep(sec)
            return False
        if stop.is_set():
            return True
        try:
            await asyncio.wait_for(stop.wait(), timeout=sec)
            return True
        except asyncio.TimeoutError:
            return False

    try:
        while not (stop and stop.is_set()):
            now=time.monotonic()
            if now>=next_proc_check:
                running=poe2_running()
                next_proc_check=now+(5.0 if running else 2.5)
            release_idle_memory(now)
            if not running:
                if displays:
                    for screen in displays.values():
                        screen.close()
                    displays.clear()
                    retry=0.0
                    focused_now=False
                if await wait_step(2.5):
                    break
                continue
            if now>=retry:
                retry=now+15.0
                for name in dict.fromkeys([os.getenv("DISPLAY",":0"),":0",":1"]):
                    if name not in displays:
                        try:
                            displays[name]=Hotkey(name)
                        except (OSError,AttributeError):
                            continue
            if not displays:
                if await wait_step(2.0):
                    break
                continue
            if now>=next_focus_check:
                was_focused=focused_now
                focused_now=any(screen.focused() for screen in displays.values())
                if focused_now and not was_focused:
                    await decky.emit("poe2_focus")
                next_focus_check=now+(1.0 if focused_now else 0.5)
            is_open=ui_active(plugin)
            if not focused_now and not is_open:
                polling=False
                if await wait_step(0.5):
                    break
                continue
            if not polling:
                # Coming back from a gap: note held keys so a held key is not seen as a new press.
                polling=True
                for screen in displays.values():
                    try:
                        screen.sync_edges()
                    except (OSError,AttributeError):
                        pass
                if await wait_step(0.06):
                    break
                continue
            for screen in displays.values():
                try:
                    hit=screen.poll()
                    game_focused=screen.focused() if hit else False
                except (OSError,AttributeError):
                    continue
                if hit in CHAT_COMMANDS:
                    if chat_allowed(plugin, game_focused):
                        try:
                            sent=await asyncio.to_thread(screen.send_chat, hit, screen.chat_keys.get(hit, 0))
                        except (OSError,AttributeError):
                            sent=False
                        if not sent:
                            _log('warning', f"ExileDeck chat command not sent: {hit}")
                    break
                action=hotkey_action(hit, ui_active(plugin), game_focused)
                action=hotkey_guarded(action, getattr(plugin, 'dismissed_at', None), time.monotonic())
                if action=='close':
                    # Toggle: close whatever ExileDeck UI is visible (or cancel a loading check),
                    # no copy/scan and no warning.
                    plugin.dismiss()
                    await decky.emit("close_overlay")
                    break
                if action=='item':
                    generation=plugin.begin_busy()
                    try:
                        raw=await asyncio.to_thread(screen.scan)
                    except (OSError,AttributeError):
                        raw=""
                    if not ui_current(plugin, generation):
                        break
                    await decky.emit("scan",raw,NO_ITEM_COPIED,generation)
                    break
                if action=='rune':
                    generation=plugin.begin_busy()
                    try:
                        raw=await asyncio.to_thread(screen.scan, screen.rune_key, 16)
                    except (OSError, AttributeError):
                        raw=''
                    if not ui_current(plugin, generation):
                        break
                    if raw and is_waystone(raw):
                        cx, cy = screen.pointer_norm()
                        ok = await plugin.scan_waystone_ocr(screen.name, raw, generation, cx, cy)
                        if not ok and ui_current(plugin, generation):
                            plugin.show_waystone_card(raw, generation)
                    else:
                        await plugin.scan_runeshape(screen.name, generation)
                    break
            if await wait_step(0.06):
                break
    finally:
        for screen in displays.values():
            screen.close()
        displays.clear()


_HEADER_NOISE_RE = re.compile(
    r'^(?:You cannot use this item\b.*|Unidentified|Corrupted|Mirrored|Split|Sanctified|Desecrated|Foil Unique|Equipped(?::.*)?|Note:.*)$',
    re.I,
)


def _clean_item_text(raw):
    if not isinstance(raw, str):
        return ''
    return raw.lstrip('\ufeff').replace('\r', '').replace('\u00a0', ' ')


def valid(raw):
    cleaned = _clean_item_text(raw).strip()
    if not cleaned or len(cleaned) >= 16000:
        return False
    # Allow PoE2 warning/notice lines (e.g. "You cannot use this item. Its stats will be ignored")
    # at the very top or between Item Class and Rarity.
    top_lines = [l.strip() for l in re.split(r'\n-{5,}\n', cleaned, maxsplit=2)[0].splitlines() if l.strip()]
    filtered = [l for l in top_lines if not _HEADER_NOISE_RE.match(l)]
    if filtered and re.match(r'^(?:Item Class: [^\n]+\n)?Rarity: ', '\n'.join(filtered)):
        return True
    # Also handle notice line followed by -------- before Item Class / Rarity
    parts = re.split(r'\n-{5,}\n', cleaned)
    for sec in parts[:2]:
        sec_lines = [l.strip() for l in sec.splitlines() if l.strip() and not _HEADER_NOISE_RE.match(l.strip())]
        if sec_lines and re.match(r'^(?:Item Class: [^\n]+\n)?Rarity: ', '\n'.join(sec_lines)):
            return True
    return False


def gem_names():
    groups = request(TRADE+'data/items',ttl=86400)['result']
    names = {e['type'] for group in groups if group.get('id')=='gem'
             for e in group.get('entries',[]) if isinstance(e.get('type'),str)
             and e['type'] not in ('Uncut Skill Gem','Uncut Spirit Gem')}
    if not names:
        raise ValueError(f'No gem names returned. Try {active_hotkey} on a gem.')
    return sorted(names,key=str.casefold)


def gem_info(raw, name):
    """Read gem-level properties before requirements. Never use required character level."""
    uncut = re.fullmatch(r'(Uncut (?:Spirit|Skill|Support) Gem)(?: \(Level (\d+)\))?',name)
    properties = re.split(r'(?m)^(?:Requirements:|Requires:|Requires Level )',raw,1)[0]

    def number(field):
        m = re.search(r'(?m)^'+field+r':\s*\+?(\d+)',properties)
        return int(m[1]) if m else None

    level = number(r'(?:Gem )?Level')
    if uncut:
        level = int(uncut[2]) if uncut[2] else level
        if not level and uncut[1]!='Uncut Support Gem':
            raise ValueError('Uncut gem level missing.')
        base = uncut[1]+(f' (Level {level})' if level else '')
        return dict(uncut=True,base=base,level=level,details=['Uncut'])
    quality = number('Quality')
    sockets = None
    m = re.search(r'(?m)^(?:Support )?Sockets:[ \t]*([^\r\n]+)',raw)
    if m:
        symbols = m[1].strip()
        if symbols.isdigit():
            sockets = int(symbols)
        elif re.fullmatch(r'[RGBWASD -]+',symbols):
            sockets = len(re.findall('[RGBWASD]',symbols))
    corrupted = 'Corrupted' in raw.splitlines()
    details = []
    if level is not None:
        details.append(f'Level {level}')
    if quality is not None:
        details.append(f'{quality}% quality')
    if sockets is not None:
        details.append(f'{sockets} sockets')
    details.append('Corrupted' if corrupted else 'Uncorrupted')
    return dict(uncut=False,level=level,quality=quality,sockets=sockets,corrupted=corrupted,details=details)


def gem_filters(item):
    if item['uncut']:
        return {}
    def exact(v):
        return {'min':v,'max':v}
    misc={'corrupted':{'option':str(item['corrupted']).lower()}}
    for prop,key in [('level','gem_level'),('sockets','gem_sockets')]:
        if item.get(prop) is not None:
            misc[key]=exact(item[prop])
    result={'misc_filters':{'filters':misc}}
    if item.get('quality') is not None:
        result['type_filters']={'filters':{'quality':exact(item['quality'])}}
    return result


POECDN = 'https://web.poecdn.com'
ICON_URLS = {}
ICON_FILES = {}
ICON_DATA = {}
COMMON_CURRENCIES = ('exalted', 'divine', 'chaos', 'regal', 'alch', 'vaal',
                     'annul', 'mirror', 'chance', 'transmute', 'augment')

COINS = {'exalted':'ex','divine':'div','chaos':'c','regal':'reg','alch':'alch',
         'chance':'ch','annul':'ann','mirror':'mir','vaal':'v','transmute':'tr',
         'augment':'aug','chaos-orb':'c','exalted-orb':'ex','divine-orb':'div'}


ICON_ALIASES = {
    'orb-of-alchemy': 'alch', 'alchemy': 'alch',
    'orb-of-annulment': 'annul', 'annulment': 'annul',
    'orb-of-augmentation': 'augment', 'augmentation': 'augment',
    'orb-of-transmutation': 'transmute', 'transmutation': 'transmute',
    'orb-of-chance': 'chance', 'mirror-of-kalandra': 'mirror',
    'regal-orb': 'regal', 'vaal-orb': 'vaal',
    'exalted-orb': 'exalted', 'divine-orb': 'divine', 'chaos-orb': 'chaos',
}
_last_icon_try = 0.0


def icon_cache_dir():
    base = os.getenv('DECKY_PLUGIN_RUNTIME_DIR') or '/tmp/exiledeck'
    folder = os.path.join(base, 'icons')
    os.makedirs(folder, exist_ok=True)
    return folder


def _store_icon_pair(key, path, data_uri):
    for k in {key, ICON_ALIASES.get(key, key)}:
        if not k:
            continue
        ICON_FILES[k] = path
        ICON_DATA[k] = data_uri
        if k.endswith('-orb'):
            ICON_FILES.setdefault(k[:-4], path)
            ICON_DATA.setdefault(k[:-4], data_uri)
        else:
            ICON_FILES.setdefault(k + '-orb', path)
            ICON_DATA.setdefault(k + '-orb', data_uri)


def load_cached_icons_from_disk():
    import base64
    try:
        folder = icon_cache_dir()
        for fname in os.listdir(folder):
            if not fname.endswith('.png'):
                continue
            key = fname[:-4]
            path = os.path.join(folder, fname)
            if 0 < os.path.getsize(path) < 262144:
                with open(path, 'rb') as f:
                    raw = f.read()
                if raw.startswith(b'\x89PNG'):
                    _store_icon_pair(key, path, 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii'))
    except OSError:
        pass


def register_icon_url(key, image):
    if not key or not isinstance(image, str) or not image:
        return
    url = image if image.startswith('https://') else POECDN + (image if image.startswith('/') else '/' + image)
    for k in {key, ICON_ALIASES.get(key, key)}:
        if not k:
            continue
        ICON_URLS[k] = url
        if k.endswith('-orb'):
            ICON_URLS.setdefault(k[:-4], url)
        else:
            ICON_URLS.setdefault(k + '-orb', url)


def load_icon_catalog():
    if not ICON_URLS:
        try:
            groups = request(TRADE + 'data/static', ttl=86400 * 7)['result']
            for g in groups:
                if not isinstance(g, dict):
                    continue
                for e in g.get('entries', []):
                    if isinstance(e, dict) and isinstance(e.get('id'), str) and isinstance(e.get('image'), str):
                        register_icon_url(e['id'], e['image'])
        except ValueError:
            pass
    if len(ICON_URLS) < 6:
        # Fallback to poe.ninja (completely independent of GGG Trade rate limits).
        try:
            league = leagues()[0] if leagues() else 'Standard'
            data = request(NINJA + urlencode(dict(league=league, type='Currency'), quote_via=quote), ttl=3600)
            core = data.get('core') or {}
            for entry in (data.get('items') or []) + (core.get('items') or []):
                if isinstance(entry, dict) and isinstance(entry.get('id'), str) and isinstance(entry.get('image'), str):
                    register_icon_url(entry['id'], entry['image'])
        except (ValueError, IndexError):
            pass


def ensure_icon_png(key):
    import base64
    if not key:
        return None
    if key in ICON_FILES and key in ICON_DATA and os.path.isfile(ICON_FILES[key]):
        return ICON_FILES[key]
    if key not in ICON_URLS:
        load_icon_catalog()
    url = ICON_URLS.get(key)
    if not url or not url.startswith('https://'):
        return None
    safe = re.sub(r'[^a-z0-9_-]', '_', key.lower())[:40]
    path = os.path.join(icon_cache_dir(), safe + '.png')
    raw = None
    if os.path.isfile(path) and 0 < os.path.getsize(path) < 262144:
        try:
            with open(path, 'rb') as f:
                raw = f.read()
        except OSError:
            raw = None
    if not raw or not raw.startswith(b'\x89PNG'):
        req = Request(url, headers={"User-Agent": AGENT, "Accept": "image/png,image/*;q=0.8"})
        try:
            with urlopen(req, timeout=8, context=tls_context()) as resp:
                raw = resp.read(262144)
        except (URLError, OSError, HTTPException):
            env = _clean_env()
            try:
                proc = subprocess.run(
                    ['/usr/bin/curl', '-q', '--proto', '=https', '--silent', '--max-time', '8',
                     '--user-agent', AGENT, url],
                    capture_output=True, timeout=10, env=env
                )
                raw = proc.stdout if proc.returncode == 0 else None
            except (OSError, subprocess.TimeoutExpired):
                raw = None
        if not raw or not raw.startswith(b'\x89PNG'):
            return None
        try:
            with open(path, 'wb') as f:
                f.write(raw)
        except OSError:
            return None
    _store_icon_pair(key, path, 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii'))
    return path


def prefetch_common_icons():
    global _last_icon_try
    _last_icon_try = time.monotonic()
    load_cached_icons_from_disk()
    if _shutting_down:
        return
    load_icon_catalog()
    for key in COMMON_CURRENCIES:
        if _shutting_down:
            return
        ensure_icon_png(key)


def coin(key):
    name = {'alch':'Alchemy','annul':'Annulment','augment':'Augmentation',
            'transmute':'Transmutation'}.get(key,key.replace('-',' ').title())
    out = dict(code=COINS.get(key,key[:4]),name=name)
    if key in ICON_DATA:
        out['icon'] = ICON_DATA[key]
    elif key in ICON_URLS:
        out['icon'] = ICON_URLS[key]
    if key in ICON_FILES:
        out['icon_path'] = ICON_FILES[key]
    return out


def quote_line(currency,amount,values=None):
    row = dict(**coin(currency),amount=f'{amount:,.5g}')
    if values:
        row.update(low=f'{min(values):g}',high=f'{max(values):g}',count=len(values))
    return row


def match_total(result):
    total = result.get('total')
    if not isinstance(total,int) or total<0:
        return None
    return f"{total:,}"+('+' if result.get('inexact') else '')


CATEGORIES = {
    'Rings': ('accessory.ring', 'Ring'),
    'Amulets': ('accessory.amulet', 'Amulet'),
    'Belts': ('accessory.belt', 'Belt'),
    'Body Armours': ('armour.chest', 'Body Armour'),
    'Boots': ('armour.boots', 'Boots'),
    'Gloves': ('armour.gloves', 'Gloves'),
    'Helmets': ('armour.helmet', 'Helmet'),
    'Shields': ('armour.shield', 'Shield'),
    'Tower Shields': ('armour.towershield', 'Tower Shield'),
    'Crest Shields': ('armour.crestshield', 'Crest Shield'),
    'Targes': ('armour.targe', 'Targe'),
    'Bucklers': ('armour.buckler', 'Buckler'),
    'Foci': ('armour.focus', 'Focus'),
    'Quivers': ('armour.quiver', 'Quiver'),
    'Bows': ('weapon.bow', 'Bow'),
    'Crossbows': ('weapon.crossbow', 'Crossbow'),
    'Wands': ('weapon.wand', 'Wand'),
    'Staves': ('weapon.staff', 'Staff'),
    'Quarterstaves': ('weapon.warstaff', 'Quarterstaff'),
    'Sceptres': ('weapon.sceptre', 'Sceptre'),
    'One Hand Maces': ('weapon.onemace', '1H Mace'),
    'Two Hand Maces': ('weapon.twomace', '2H Mace'),
    'One Hand Swords': ('weapon.onesword', '1H Sword'),
    'Two Hand Swords': ('weapon.twosword', '2H Sword'),
    'One Hand Axes': ('weapon.oneaxe', '1H Axe'),
    'Two Hand Axes': ('weapon.twoaxe', '2H Axe'),
    'Claws': ('weapon.claw', 'Claw'),
    'Daggers': ('weapon.dagger', 'Dagger'),
    'Flails': ('weapon.flail', 'Flail'),
    'Spears': ('weapon.spear', 'Spear'),
    'Talismans': ('weapon.talisman', 'Talisman'),
    'Jewels': ('jewel', 'Jewel'),
    'Waystones': ('map.waystone', 'Waystone'),
    'Tablets': ('map.tablet', 'Tablet'),
    'Tablet': ('map.tablet', 'Tablet'),
    'Charms': ('flask.charm', 'Charm'),
    'Life Flasks': ('flask.life', 'Life Flask'),
    'Mana Flasks': ('flask.mana', 'Mana Flask'),
    'Relics': ('sanctum.relic', 'Relic'),
}
# Magic-only items whose price depends on the base and on every affix.
FLASK_RELIC_CLASSES = ('Charms', 'Life Flasks', 'Mana Flasks', 'Relics')

# Lowest item level that unlocks every modifier tier (poe2db, 2027-01-01). Higher levels add nothing.
TOP_TIER_ILVL = 82
TOP_TIER_ILVL_BY_CATEGORY = {'weapon.wand': 80, 'weapon.staff': 80}


def search_ilvl(item):
    """Item level to search from: the item's own, capped where no better tier is left."""
    category = item.get('category') or ''
    if item.get('rarity') == 'Unique' or not category.startswith(('armour.', 'weapon.', 'accessory.')):
        return item['ilvl']
    return min(item['ilvl'], TOP_TIER_ILVL_BY_CATEGORY.get(category, TOP_TIER_ILVL))


MOD_KINDS = ('explicit', 'implicit', 'enchant', 'rune', 'fractured', 'desecrated')

META_LINE = re.compile(
    r'^(?:Item Class|Rarity|Quality|Item Level|Requirements|Requires|Level|Str|Dex|Int|'
    r'Sockets|Armour|Evasion Rating|Energy Shield|Spirit|Block chance|Physical Damage|'
    r'Elemental Damage|Chaos Damage|Critical Hit Chance|Attacks per Second|Weapon Range|'
    r'Consumes \d+ of|Currently has|'
    r'Reload Time|Charm Slots|Radius|Waystone Tier|Monster Pack Size|Item Rarity|'
    r'Corrupted|Unidentified|Mirrored|Split|Note|Grants Skill|Place into|Right click|'
    r'Can only be equipped|Limited to|Stack Size|Uses|Lasts|Recovers|'
    # Only with a colon: modifiers can start with the same words.
    r'(?:Fire|Cold|Lightning) Damage(?=(?: \([^)]*\))?:))\b'
)


def calc_min(roll, percent):
    if roll is None or percent <= 0:
        return None
    if roll < 1:
        return round(roll * percent / 100.0, 2)
    return max(1, int(roll * percent / 100.0))


def _int_if_whole(v):
    return int(v) if float(v).is_integer() else v


def round_half_up(x):
    return int(math.floor(x + 0.5))


def scaled_range(lo, hi, scale_pct):
    """Scale an 'X to Y' mod by a percentage; integers, >= 0, X <= Y."""
    a = max(0, round_half_up(lo * scale_pct / 100.0))
    b = max(0, round_half_up(hi * scale_pct / 100.0))
    return (a, b) if a <= b else (b, a)


def range_query_min(lo, hi, scale_pct):
    """Trade min (average) for the shown 'X to Y' minimum; floored so the shown range is never excluded."""
    if scale_pct is None or scale_pct <= 0:
        return None
    a, b = scaled_range(lo, hi, scale_pct)
    if a <= 0 and b <= 0:
        return None
    return math.floor((a + b) / 2.0 + 1e-9)


def range_scale_for_min(lo, hi, minimum, percent=80):
    """Recover the scale the UI used for a searched average minimum."""
    if minimum is None:
        return None
    candidates = []
    if percent and percent > 0:
        candidates.append(percent)
    candidates += [p for p in range(100, 0, -5)]
    for s in candidates:
        if range_query_min(lo, hi, s) == minimum:
            return s
    avg = (lo + hi) / 2.0
    return minimum / avg * 100.0 if avg else 0


def is_range_mod(mod):
    return mod.get('lo') is not None and mod.get('hi') is not None


def relative_time(iso_str):
    if not isinstance(iso_str, str) or not iso_str:
        return ''
    try:
        dt = datetime.fromisoformat(iso_str.replace('Z', '+00:00'))
        secs = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except ValueError:
        return ''
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m"
    if secs < 86400:
        return f"{secs // 3600}h"
    return f"{secs // 86400}d"


def load_stats():
    groups = request(TRADE + 'data/stats', ttl=86400)['result']
    by_kind = defaultdict(dict)
    for g in groups:
        if not isinstance(g, dict) or g.get('id') not in MOD_KINDS + ('sanctum',):
            continue
        bucket = by_kind[g['id']]
        for e in g.get('entries', []):
            if isinstance(e, dict) and e.get('text') and e.get('id') and 'option' not in e:
                bucket[e['text'].replace('+#', '#')] = e['id']
    return by_kind


ADV_RANGE = re.compile(r'\(([-+]?\d+(?:\.\d+)?)-([-+]?\d+(?:\.\d+)?)\)')

ROLL_WITH_RANGE = re.compile(
    r'(\d+(?:\.\d+)?)(?:\(([-+]?\d+(?:\.\d+)?)[-–]([-+]?\d+(?:\.\d+)?)\))?')


def tier_floor(line):
    """Lower end of the tier range for each number in an advanced mod line; a fixed number is its own lower end."""
    return [_int_if_whole(min(float(v) for v in m if v)) for m in ROLL_WITH_RANGE.findall(line)]


def has_tier_min(item):
    return any('tier_min' in m for m in item['mods'])


def flask_relic_patterns(pattern, item_class):
    """Trade wordings to try for a flask, charm or relic line -> [(pattern, negated)]."""
    pattern = pattern.replace('# metres ', '# metre ')
    suffix = {'Charms': ' (Charm)', 'Relics': ''}.get(item_class, ' (Flask)')
    out = [(pattern, False), (pattern + suffix, False)]
    # The trade site lists '31% reduced X' as '#% increased X' with a negative value.
    for word, opposite in (('% reduced ', '% increased '), ('% less ', '% more ')):
        if word in pattern:
            opposite_pattern = pattern.replace(word, opposite, 1)
            out += [(opposite_pattern, True), (opposite_pattern + suffix, True)]
    return out


def parse_mods(parts, by_kind, item_class=''):
    mods = []
    # Only advanced descriptions show ranges, so only there a missing range means a fixed value.
    advanced = any(line.strip().startswith('{') for section in parts[1:] for line in section.splitlines())
    unmatched = []
    seen_ids = set()
    for section in parts[1:]:
        pending_affix = None
        pending_tier = None
        header_kind = ''
        header_tier = None
        for raw_line in section.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith('{'):
                affix_m = re.search(r'\b(Prefix|Suffix|Implicit|Enchant|Rune|Fractured|Desecrated)\b', line)
                tier_m = re.search(r'\(Tier:\s*(\d+)\)', line)
                pending_affix = affix_m[1] if affix_m else None
                pending_tier = int(tier_m[1]) if tier_m else None
                header_kind = (pending_affix or '').lower()
                header_tier = pending_tier
                continue
            if META_LINE.match(line):
                pending_affix = pending_tier = None
                continue
            adv_ranges = [(float(a), float(b)) for a, b in ADV_RANGE.findall(line)]
            tag_m = re.search(r'\s*\((implicit|enchant|rune|fractured|desecrated|crafted)\)\s*$', line)
            # Advanced descriptions name the kind in the '{ Implicit Modifier ... }' header;
            # the line itself often has no '(implicit)' suffix. The header counts for every line below it.
            kind = tag_m[1] if tag_m else (header_kind if header_kind in MOD_KINDS else 'explicit')
            if kind == 'crafted':
                kind = 'explicit'
            clean = re.sub(r'\s*\((?:implicit|enchant|rune|fractured|desecrated|crafted|augmented|unscalable)\)', '', line).strip()
            clean = re.sub(r'\([-+]?\d+(?:\.\d+)?[-–][-+]?\d+(?:\.\d+)?\)', '', clean)
            clean = re.sub(r'\s+[-\u2013\u2014]\s+Unscalable Value$', '', clean)
            clean = re.sub(r'\s{2,}', ' ', clean).strip()
            pattern = re.sub(r'\+?\d+(?:\.\d+)?', '#', clean)
            search_order = {
                'implicit': ('implicit',),
                'enchant': ('enchant',),
                'rune': ('rune', 'enchant'),
                # Trade's explicit ids also match fractured and desecrated rolls; the other ids match only their own kind.
                'fractured': ('explicit', 'fractured'),
                'desecrated': ('explicit', 'desecrated'),
            }.get(kind, ('explicit',))
            stat_id = None
            negated = False
            matched_kind = kind
            prefer_local = item_class in ARMOUR_CLASSES or item_class in WEAPON_CLASSES
            local_pat = pattern + ' (Local)'
            for k in search_order:
                bucket = by_kind.get(k, {})
                if prefer_local and local_pat in bucket:
                    stat_id = bucket[local_pat]
                    matched_kind = k
                    break
                if pattern in bucket:
                    stat_id = bucket[pattern]
                    matched_kind = k
                    break
            if item_class in FLASK_RELIC_CLASSES:
                # Relic modifiers have their own stat group; the same wording under 'explicit' finds no relics.
                bucket = by_kind.get('sanctum' if item_class == 'Relics' else matched_kind, {})
                stat_id, negated = next(((bucket[p], neg) for p, neg in flask_relic_patterns(pattern, item_class)
                                         if p in bucket), (None, False))
            if kind in ('fractured', 'desecrated'):
                matched_kind = kind  # keep the tag in the overlay
            hashes = pattern.count('#')
            if stat_id and hashes <= 2 and not re.search(r'-\d', clean):
                nums = [float(x) for x in re.findall(r'\d+(?:\.\d+)?', clean)]
                roll = None
                if hashes == 1 and len(nums) >= 1:
                    roll = nums[0]
                    if roll <= 0:
                        pending_affix = pending_tier = None
                        continue
                elif hashes == 2 and len(nums) >= 2:
                    roll = round((nums[0] + nums[1]) / 2.0, 1)
                    if roll <= 0:
                        pending_affix = pending_tier = None
                        continue
                if stat_id not in seen_ids or roll is not None:
                    seen_ids.add(stat_id)
                    mod = dict(
                        label=clean,
                        id=stat_id,
                        roll=int(roll) if isinstance(roll, float) and roll.is_integer() else roll,
                        min=calc_min(roll, 80),
                        kind=matched_kind,
                    )
                    own = by_kind.get('fractured', {})
                    fractured_id = kind == 'fractured' and (prefer_local and own.get(local_pat) or own.get(pattern))
                    if fractured_id and fractured_id != stat_id:
                        mod['fractured_id'] = fractured_id  # lets the overlay search fractured rolls only
                    if hashes == 2 and len(nums) >= 2:
                        range_m = re.search(r'(\d+(?:\.\d+)?)\s+to\s+(\d+(?:\.\d+)?)', clean, re.I)
                        if range_m:
                            mod['lo'] = _int_if_whole(float(range_m.group(1)))
                            mod['hi'] = _int_if_whole(float(range_m.group(2)))
                    if adv_ranges:
                        mod['adv'] = [[_int_if_whole(a), _int_if_whole(b)] for a, b in adv_ranges]
                    low = tier_floor(line) if advanced and roll is not None else []
                    if len(low) == hashes and sum(low) > 0:
                        if is_range_mod(mod):
                            mod['tier_range'] = low
                        mod['tier_min'] = low[0] if hashes == 1 else math.floor(sum(low) / 2.0 + 1e-9)
                    if pending_tier is not None:
                        mod['tier'] = pending_tier
                    if pending_affix:
                        mod['affix'] = pending_affix
                    if negated:
                        mod['negated'] = True
                    mod['source_tier'] = header_tier
                    mods.append(mod)
            elif re.search(r'[A-Za-z]', clean) and (re.search(r'\d', clean) or pending_affix) and len(clean) < 120:
                if len(unmatched) < 8 and not clean.startswith('"'):
                    unmatched.append(clean)
            pending_affix = pending_tier = None
    return merge_repeated_mods(mods), unmatched


def roll_spans(mod):
    """Range of each number in a mod line; a fixed number is its own range."""
    adv = mod.get('adv') or []
    if is_range_mod(mod):
        if len(adv) == 1:  # "Adds 1 to 15(10-20)": the fixed end is the low one
            return [[mod['lo'], mod['lo']], adv[0]]
        return adv or [[mod['lo'], mod['lo']], [mod['hi'], mod['hi']]]
    return adv or [[mod['roll'], mod['roll']]]


def fractured_min(mod, minimum):
    """Minimum for the fractured part of a summed modifier."""
    share = mod.get('fractured_share')
    return minimum if minimum is None or not share else max(1, math.floor(minimum * share + 1e-9))


def merge_repeated_mods(mods):
    """Add up lines with the same stat id, e.g. a hybrid affix next to the plain one.
    Trade knows one value per stat, the sum, so the item gets one row and one filter."""
    groups = defaultdict(list)
    for m in mods:
        groups[m['id']].append(m)
    for group in groups.values():
        tiers = [m.pop('source_tier') for m in group]
        mod = group[0]
        ranged = is_range_mod(mod)
        if len(group) == 1 or any(is_range_mod(m) != ranged or m.get('negated') != mod.get('negated') for m in group):
            continue
        # Other lines with two numbers, e.g. "5 Rage every 3 seconds", have no meaningful sum.
        if not ranged and len(re.findall(r'\d+(?:\.\d+)?', mod['label'])) != 1:
            continue
        fractured = [m for m in group if m.get('fractured_id')]
        if fractured and len(fractured) < len(group):
            # Trade's fractured id sees only the fractured part of the sum.
            fractured_id = fractured[0]['fractured_id']
            mod.pop('fractured_id', None)
            if not ranged:
                mod['fractured_id'] = fractured_id
                mod['fractured_share'] = sum(m['roll'] for m in fractured) / sum(m['roll'] for m in group)
        if any(m.get('adv') for m in group):
            mod['adv'] = [[_num(sum(min(s) for s in spans)), _num(sum(max(s) for s in spans))]
                          for spans in zip(*map(roll_spans, group))]
        if all('tier_min' in m for m in group):
            if ranged:
                mod['tier_range'] = [_num(sum(ends)) for ends in zip(*(m['tier_range'] for m in group))]
                mod['tier_min'] = math.floor(sum(mod['tier_range']) / 2.0 + 1e-9)
            else:
                mod['tier_min'] = _num(sum(m['tier_min'] for m in group))
        else:
            mod.pop('tier_min', None)
            mod.pop('tier_range', None)
        if ranged:
            mod['parts'] = ' + '.join(f"{m['lo']} to {m['hi']}" for m in group)
            mod['lo'], mod['hi'] = (_num(sum(m[end] for m in group)) for end in ('lo', 'hi'))
            mod['roll'] = _num(round((mod['lo'] + mod['hi']) / 2.0, 1))
            mod['label'] = re.sub(r'\d+(?:\.\d+)? to \d+(?:\.\d+)?', f"{mod['lo']} to {mod['hi']}", mod['label'],
                                  count=1, flags=re.I)
        else:
            mod['parts'] = ' + '.join(str(m['roll']) for m in group)
            mod['roll'] = _num(sum(m['roll'] for m in group))
            mod['label'] = re.sub(r'\d+(?:\.\d+)?', str(mod['roll']), mod['label'], count=1)
        mod['min'] = calc_min(mod['roll'], 80)
        if all(tiers):
            mod['tier'] = min(tiers)
            mod['tiers'] = tiers
    return [group[0] for group in groups.values()]



# --- Item properties, pseudo totals and potential crafting (trade filter ids verified
# against https://www.pathofexile.com/api/trade2/data/filters and /data/stats) ---

SHIELD_CLASSES = ('Shields', 'Tower Shields', 'Crest Shields', 'Targes')
ARMOUR_CLASSES = ('Body Armours', 'Boots', 'Gloves', 'Helmets') + SHIELD_CLASSES + ('Bucklers', 'Foci')
WEAPON_CLASSES = ('Bows', 'Crossbows', 'Wands', 'Staves', 'Quarterstaves', 'Sceptres',
                  'One Hand Maces', 'Two Hand Maces', 'One Hand Swords', 'Two Hand Swords',
                  'One Hand Axes', 'Two Hand Axes', 'Claws', 'Daggers', 'Flails', 'Spears', 'Talismans')
# Normal augment sockets an unmodified item of this class can reach (Artificer's Orb).
MAX_SOCKETS = {
    'Body Armours': 2, 'Bows': 2, 'Crossbows': 2, 'Staves': 2, 'Quarterstaves': 2,
    'Two Hand Maces': 2, 'Two Hand Swords': 2, 'Two Hand Axes': 2, 'Talismans': 2,
    'Helmets': 1, 'Gloves': 1, 'Boots': 1, 'Shields': 1, 'Tower Shields': 1, 'Crest Shields': 1, 'Targes': 1, 'Bucklers': 1, 'Foci': 1,
    'One Hand Maces': 1, 'One Hand Swords': 1, 'One Hand Axes': 1, 'Claws': 1,
    'Daggers': 1, 'Spears': 1, 'Flails': 1, 'Wands': 1, 'Sceptres': 1,
}
UNIQUE_SOCKETS = {
    "Atziri's Splendour": 6, "Runeseeker's Call": 5, 'Greymake': 4, 'Morior Invictus': 4,
    'The Bringer of Rain': 4, "Serle's Grit": 3, 'Darkness Enthroned': 2,
    "Mahuxotl's Machination": 2,
}
TARGET_QUALITY = 20
QUALITY_ID = 'type.quality'

PSEUDO_IDS = {
    'ele_res': 'pseudo.pseudo_total_elemental_resistance',
    'total_res': 'pseudo.pseudo_total_resistance',
    'fire_res': 'pseudo.pseudo_total_fire_resistance',
    'cold_res': 'pseudo.pseudo_total_cold_resistance',
    'lightning_res': 'pseudo.pseudo_total_lightning_resistance',
    'chaos_res': 'pseudo.pseudo_total_chaos_resistance',
    'attributes': 'pseudo.pseudo_total_attributes',
    'life': 'pseudo.pseudo_total_life',
    'mana': 'pseudo.pseudo_total_mana',
}
EMPTY_AFFIX_IDS = {
    'prefix': 'pseudo.pseudo_number_of_empty_prefix_mods',
    'suffix': 'pseudo.pseudo_number_of_empty_suffix_mods',
}
EQUIP_IDS = {
    'ar': 'equipment.ar', 'ev': 'equipment.ev', 'es': 'equipment.es',
    'dps': 'equipment.dps', 'pdps': 'equipment.pdps', 'edps': 'equipment.edps',
    'aps': 'equipment.aps', 'sockets': 'equipment.rune_sockets',
    'block': 'equipment.block', 'crit': 'equipment.crit', 'spirit': 'equipment.spirit',
    'ward': 'equipment.ward',
}

_ELE = ('fire', 'cold', 'lightning')
RES_SOURCES = {
    'all elemental resistances': (_ELE, False),
    'fire resistance': (('fire',), False),
    'cold resistance': (('cold',), False),
    'lightning resistance': (('lightning',), False),
    'fire and lightning resistances': (('fire', 'lightning'), False),
    'fire and cold resistances': (('fire', 'cold'), False),
    'cold and lightning resistances': (('cold', 'lightning'), False),
    'chaos resistance': ((), True),
    'fire and chaos resistances': (('fire',), True),
    'cold and chaos resistances': (('cold',), True),
    'lightning and chaos resistances': (('lightning',), True),
    'all resistances': (_ELE, True),
}
ATTR_SOURCES = {
    'all attributes': ('str', 'dex', 'int'),
    'strength': ('str',),
    'dexterity': ('dex',),
    'intelligence': ('int',),
    'strength and intelligence': ('str', 'int'),
    'strength and dexterity': ('str', 'dex'),
    'dexterity and intelligence': ('dex', 'int'),
}
# The game copies weapon damage from 1,000 up with a thousands separator, e.g. '414-1,043'.
_NUMBER = r'(?:\d{1,3}(?:,\d{3})+|\d+)'


def _to_float(text):
    return float(text.replace(',', ''))


_RES_RE = re.compile(r'^\+?(\d+(?:\.\d+)?)% to (.+)$')
_ATTR_RE = re.compile(r'^\+?(\d+(?:\.\d+)?) to (.+)$')


def _num(v):
    v = round(float(v), 2)
    return int(v) if v.is_integer() else v


def resistance_source(label):
    m = _RES_RE.match(label.strip())
    if not m:
        return None
    info = RES_SOURCES.get(m.group(2).strip().lower())
    return (float(m.group(1)),) + info if info else None


def attribute_source(label):
    m = _ATTR_RE.match(label.strip())
    if not m:
        return None
    attrs = ATTR_SOURCES.get(m.group(2).strip().lower())
    return (float(m.group(1)), attrs) if attrs else None


def _extra(label, ident, roll, kind, sources=(), default=False, **more):
    roll = _num(roll)
    row = dict(label=label, id=ident, roll=roll, min=calc_min(roll, 80), kind=kind,
               sources=list(sources), default=default)
    row.update(more)
    return row


def pseudo_mods(mods, allow_single=False):
    """Pseudo totals built from the item's own modifier lines.
    allow_single: also offer the total for a single resistance or attribute (rare/magic items)."""
    mods = [m for m in mods if not m['id'].startswith('sanctum.')]  # relic stats only count inside the trial
    res = {m['id']: resistance_source(m['label']) for m in mods if m.get('roll')}
    res = {k: v for k, v in res.items() if v}
    attrs = {m['id']: attribute_source(m['label']) for m in mods if m.get('roll')}
    attrs = {k: v for k, v in attrs.items() if v}
    out = []
    ele_total, ele_sources, per_ele = 0.0, [], {e: [0.0, []] for e in _ELE}
    chaos_total, chaos_sources = 0.0, []
    for m in mods:
        src = res.get(m['id'])
        if not src:
            continue
        value, elements, chaos = src
        if elements:
            ele_total += value * len(elements)
            ele_sources.append(m['id'])
        for e in elements:
            per_ele[e][0] += value
            per_ele[e][1].append(m['id'])
        if chaos:
            chaos_total += value
            chaos_sources.append(m['id'])
    distinct_ele = sum(1 for e in _ELE if per_ele[e][1])
    if ele_sources and (allow_single or len(ele_sources) >= 2 or distinct_ele >= 2 or
                        any(len(res[s][1]) >= 2 for s in ele_sources)):
        out.append(_extra(f'+{_num(ele_total)}% total Elemental Resistance', PSEUDO_IDS['ele_res'],
                          ele_total, 'pseudo', ele_sources, True, group='res'))
    for e in _ELE:
        total, sources = per_ele[e]
        if len(sources) >= 2:
            out.append(_extra(f'+{_num(total)}% total to {e.title()} Resistance', PSEUDO_IDS[e + '_res'],
                              total, 'pseudo', sources, False, group='res'))
    if chaos_sources and (allow_single or len(chaos_sources) >= 2):
        out.append(_extra(f'+{_num(chaos_total)}% total to Chaos Resistance', PSEUDO_IDS['chaos_res'],
                          chaos_total, 'pseudo', chaos_sources, False, group='res'))
    if ele_sources and chaos_sources:
        total = ele_total + chaos_total
        out.append(_extra(f'+{_num(total)}% total Resistance', PSEUDO_IDS['total_res'], total, 'pseudo',
                          list(dict.fromkeys(ele_sources + chaos_sources)), False, group='res'))
    attr_sources = [m for m in mods if m['id'] in attrs]
    if attr_sources and (allow_single or len(attr_sources) >= 2 or len(attrs[attr_sources[0]['id']][1]) == 3):
        total = sum(attrs[m['id']][0] * len(attrs[m['id']][1]) for m in attr_sources)
        out.append(_extra(f'+{_num(total)} total to Attributes', PSEUDO_IDS['attributes'], total, 'pseudo',
                          [m['id'] for m in attr_sources], True, group='attr'))
    life = [m for m in mods if m.get('roll') and re.match(r'^\+?\d+(?:\.\d+)? to maximum Life$', m['label'].strip())]
    if life:
        str_sources = [m for m in attr_sources if 'str' in attrs[m['id']][1]]
        if str_sources:
            total = sum(m['roll'] for m in life) + 2 * sum(attrs[m['id']][0] for m in str_sources)
            out.append(_extra(f'+{_num(total)} total maximum Life', PSEUDO_IDS['life'], total, 'pseudo',
                              [m['id'] for m in life + str_sources], False, group='life'))
    mana = [m for m in mods if m.get('roll') and re.match(r'^\+?\d+(?:\.\d+)? to maximum Mana$', m['label'].strip())]
    if mana:
        int_sources = [m for m in attr_sources if 'int' in attrs[m['id']][1]]
        if int_sources:
            total = sum(m['roll'] for m in mana) + 2 * sum(attrs[m['id']][0] for m in int_sources)
            out.append(_extra(f'+{_num(total)} total maximum Mana', PSEUDO_IDS['mana'], total, 'pseudo',
                              [m['id'] for m in mana + int_sources], False, group='mana'))
    return out


def add_pseudo_tier_min(extras, mods):
    """Tier minimum of a pseudo total: the same total built from the lower ends of its sources."""
    lowered = [dict(m, roll=m['tier_min'], label=re.sub(r'\d+(?:\.\d+)?', str(m['tier_min']), m['label'], count=1))
               for m in mods if 'tier_min' in m]
    totals = {e['id']: e['roll'] for e in pseudo_mods(lowered, allow_single=True)}
    for e in extras:
        if e['id'] in totals:
            e['tier_min'] = totals[e['id']]


def raise_tier_min(item):
    """Wide tiers can start below 80% of the roll; never search lower than that."""
    for m in item['mods']:
        if 'tier_min' not in m:
            continue
        percent_min = range_query_min(m['lo'], m['hi'], 80) if is_range_mod(m) else m['min']
        if percent_min is not None and percent_min > m['tier_min']:
            m['tier_min'] = percent_min
            m.pop('tier_range', None)
    for e in item.get('extras') or []:
        if 'tier_min' in e:
            e['tier_min'] = max(e['tier_min'], e['min'])


def _damage_average(text):
    text = re.sub(r'\([^)]*\)', '', text)
    total, found = 0.0, False
    number = '(' + _NUMBER + r'(?:\.\d+)?)'
    for a, b in re.findall(number + r'\s*-\s*' + number, text):
        total += (_to_float(a) + _to_float(b)) / 2
        found = True
    return total if found else None


def parse_properties(raw):
    props = {}
    single_ele = {}
    for line in raw.replace('\r', '').splitlines():
        line = line.strip()
        m = re.match(r'^Quality(?: \([^)]*\))?:\s*\+?(\d+)%', line)
        if m:
            props['quality'] = int(m.group(1))
            continue
        m = re.match(r'^Sockets:\s*(.*)$', line)
        if m:
            props['sockets'] = len(re.findall(r'\bS\b', m.group(1)))
            props['has_socket_line'] = True
            continue
        for key, name in (('ar', 'Armour'), ('ev', 'Evasion Rating'), ('es', 'Energy Shield'),
                          ('ward', 'Runic Ward'), ('spirit', 'Spirit')):
            m = re.match(r'^' + name + r'(?: \([^)]*\))?:\s*(' + _NUMBER + ')', line)
            if m:
                props[key] = int(_to_float(m.group(1)))
        m = re.match(r'^Attacks per Second(?: \([^)]*\))?:\s*(\d+(?:\.\d+)?)', line)
        if m:
            props['aps'] = float(m.group(1))
        m = re.match(r'^Block chance(?: \([^)]*\))?:\s*(\d+(?:\.\d+)?)%', line)
        if m:
            props['block'] = float(m.group(1))
            continue
        m = re.match(r'^Critical Hit Chance(?: \([^)]*\))?:\s*(\d+(?:\.\d+)?)%', line)
        if m:
            props['crit'] = float(m.group(1))
        for key, name in (('phys', 'Physical Damage'), ('ele', 'Elemental Damage'), ('chaos', 'Chaos Damage')):
            m = re.match(r'^' + name + r'(?: \([^)]*\))?:\s*(.+)$', line)
            if m:
                avg = _damage_average(m.group(1))
                if avg:
                    props[key] = avg
        # A weapon with only one element shows e.g. 'Lightning Damage: 10-273 (lightning)' instead of 'Elemental Damage'.
        m = re.match(r'^(Fire|Cold|Lightning) Damage(?: \([^)]*\))?:\s*(.+)$', line)
        if m:
            avg = _damage_average(m.group(2))
            if avg:
                single_ele[m.group(1)] = avg
    if single_ele and 'ele' not in props:
        props['ele'] = sum(single_ele.values())
    return props


def max_sockets(item_class, name, base):
    for key in (name, base):
        if key in UNIQUE_SOCKETS:
            return UNIQUE_SOCKETS[key]
    return MAX_SOCKETS.get(item_class, 0)


def property_filters(item, raw, item_class):
    """Defence, DPS and socket filters, with current and 'potential' (20% quality / max sockets) values."""
    props = parse_properties(raw)
    lines = [l.strip() for l in raw.replace('\r', '').splitlines()]
    modifiable = not any(l in ('Corrupted', 'Mirrored', 'Sanctified') for l in lines)
    quality = props.get('quality', 0)
    item['quality'] = quality
    item['modifiable'] = modifiable
    q20 = modifiable and quality < TARGET_QUALITY
    factor = (1 + TARGET_QUALITY / 100) / (1 + quality / 100) if q20 else 1.0
    out = []
    if item_class in ARMOUR_CLASSES:
        for key, name in (('ar', 'Armour'), ('ev', 'Evasion Rating'), ('es', 'Energy Shield')):
            if props.get(key):
                cur = props[key]
                pot = math.floor(cur * factor + 1e-9)
                out.append(_extra(f'{name}: {cur}', EQUIP_IDS[key], cur, 'property', default=True,
                                  current=cur, potential=pot, scales=True))
    if item_class in WEAPON_CLASSES and props.get('aps'):
        aps = props['aps']
        phys = props.get('phys', 0.0) * aps
        ele = props.get('ele', 0.0) * aps
        chaos = props.get('chaos', 0.0) * aps
        total = phys + ele + chaos
        if total > 0:
            pot_phys = math.floor(props.get('phys', 0.0) * factor + 1e-9) * aps if q20 else phys
            out.append(_extra(f'DPS: {total:.1f}', EQUIP_IDS['dps'], math.floor(total * 10) / 10, 'property',
                              default=True, current=math.floor(total * 10) / 10,
                              potential=math.floor((pot_phys + ele + chaos) * 10) / 10, scales=bool(phys)))
        if phys > 0:
            out.append(_extra(f'Physical DPS: {phys:.1f}', EQUIP_IDS['pdps'], math.floor(phys * 10) / 10, 'property',
                              default=ele > 0 and phys / total >= 0.67, current=math.floor(phys * 10) / 10,
                              potential=math.floor(math.floor(props['phys'] * factor + 1e-9) * aps * 10) / 10,
                              scales=True))
        if ele > 0:
            v = math.floor(ele * 10) / 10
            out.append(_extra(f'Elemental DPS: {ele:.1f}', EQUIP_IDS['edps'], v, 'property',
                              default=ele / total >= 0.15 and phys > 0, current=v, potential=v, scales=False))
    # Extra property filters (trade2 equipment filter ids verified against /api/trade2/data/filters).
    if props.get('block') and item_class in SHIELD_CLASSES + ('Bucklers',):
        v = _num(props['block'])
        out.append(_extra(f'Block: {v}%', EQUIP_IDS['block'], v, 'property', default=False,
                          current=v, potential=v, scales=False))
    if item_class in WEAPON_CLASSES:
        if props.get('crit'):
            v = _num(props['crit'])
            out.append(_extra(f'Critical Hit Chance: {v}%', EQUIP_IDS['crit'], v, 'property', default=False,
                              current=v, potential=v, scales=False))
        if props.get('aps'):
            v = _num(props['aps'])
            out.append(_extra(f'Attacks per Second: {v}', EQUIP_IDS['aps'], v, 'property', default=False,
                              current=v, potential=v, scales=False))
    if props.get('spirit'):
        v = props['spirit']
        out.append(_extra(f'Spirit: {v}', EQUIP_IDS['spirit'], v, 'property', default=False,
                          current=v, potential=v, scales=False))
    if props.get('ward'):
        v = props['ward']
        out.append(_extra(f'Runic Ward: {v}', EQUIP_IDS['ward'], v, 'property', default=False,
                          current=v, potential=v, scales=False))
    sockets = props.get('sockets', 0)
    top = max_sockets(item_class, item.get('name', ''), item.get('base', ''))
    potential = max(sockets, top) if modifiable else sockets
    # Above the normal limits: an Exceptional base, or a socket / quality gained by corruption.
    # An unidentified unique may have more sockets of its own, so its count says nothing.
    extra_socket = item_class in MAX_SOCKETS and sockets > top and not item.get('unidentified')
    overquality = item_class in ARMOUR_CLASSES + WEAPON_CLASSES and quality > TARGET_QUALITY
    if extra_socket or overquality:
        item['exceptional'] = ([f'{sockets} sockets'] if extra_socket else []) + \
                              ([f'{quality}% quality'] if overquality else [])
    if item_class in MAX_SOCKETS or sockets:
        if potential > 0 or sockets > 0:
            out.append(_extra(f'Augment Sockets: {sockets}', EQUIP_IDS['sockets'], sockets, 'property',
                              default=extra_socket, current=sockets, potential=potential, scales=False,
                              potential_default=potential > sockets, exceptional=extra_socket))
            item['sockets'] = sockets
            item['potential_sockets'] = potential
    if overquality:
        # Off on rares: their defences and DPS already include the quality.
        out.append(_extra(f'Quality: {quality}%', QUALITY_ID, quality, 'property',
                          default=item['rarity'] != 'Rare', current=quality, potential=quality, scales=False,
                          exact=True, exceptional=True))
    item['quality_potential'] = bool(q20 and any(p.get('scales') and p['potential'] != p['current'] for p in out))
    return out


# One header per affix, also for hybrid, desecrated, fractured, crafted and unrevealed ones.
_AFFIX_HEADER_RE = re.compile(r'^\s*\{[^"}]*\b(Prefix|Suffix) Modifier\b', re.M)
_AFFIX_ALLOWED_RE = re.compile(r'^\s*([-+]\d+)(?:\([^)]*\))? (Prefix|Suffix) Modifiers? allowed\b', re.M)


def empty_affix_filters(item, raw):
    """Optional rows for the open prefix and suffix slots of a rare or magic item that can still be modified."""
    used = [m.lower() for m in _AFFIX_HEADER_RE.findall(raw)]
    if item['rarity'] not in ('Rare', 'Magic') or not item.get('modifiable') or not used:
        return []
    if item.get('category') == 'map.waystone':
        return []  # open slots do not matter for a Waystone's price
    if item['rarity'] == 'Magic':
        base = 1
    else:
        base = 2 if item.get('category') in ('jewel', 'map.tablet') else 3
    slots = {'prefix': base, 'suffix': base}
    for change, side in _AFFIX_ALLOWED_RE.findall(raw):
        slots[side.lower()] += int(change)
    free = {side: top - used.count(side) for side, top in slots.items()}
    # A 'property' although the id is a pseudo stat: it replaces no mods, so it stays with individual mods.
    return [_extra(f'Empty {side.title()} Modifiers: {count}', EMPTY_AFFIX_IDS[side], count, 'property',
                   current=count, exact=True, min=count)
            for side, count in free.items() if count > 0]


def unique_range_min(roll, lo, hi, percent):
    """Default minimum for a variable unique roll: Min % of the roll's position inside its range."""
    if roll is None or percent is None or percent <= 0:
        return None
    if hi < lo:
        lo, hi = hi, lo
    value = lo + (float(roll) - lo) * percent / 100.0
    value = max(lo, min(float(roll), value)) if roll >= lo else value
    if float(roll) < 1 or abs(value - round(value)) > 1e-9 and float(roll) != int(roll):
        return round(value, 2)
    return int(math.floor(value + 1e-9))


def unique_variable_mods(mods):
    """Keep only unique mods whose advanced description shows a roll range wider than one value."""
    advanced = any(m.get('adv') for m in mods)
    if not advanced:
        for m in mods:
            m.pop('adv', None)
        return mods, False
    kept = []
    for m in mods:
        adv = m.pop('adv', None)
        if not adv or m.get('roll') is None:
            continue
        variable = [r for r in adv if r[0] != r[1]]
        if not variable:
            continue
        if is_range_mod(m) and len(adv) >= 2:
            lo = (adv[0][0] + adv[1][0]) / 2.0
            hi = (adv[0][1] + adv[1][1]) / 2.0
            m['range_text'] = (f"{m['lo']} to {m['hi']} ("
                               f"{fmt_num(min(adv[0]))}–{fmt_num(max(adv[0]))} to {fmt_num(min(adv[1]))}–{fmt_num(max(adv[1]))})")
        else:
            lo, hi = adv[0]
            m['range_text'] = f"{fmt_num(m['roll'])} ({fmt_num(min(lo, hi))}–{fmt_num(max(lo, hi))})"
        if hi < lo:
            lo, hi = hi, lo
        m['roll_lo'] = _int_if_whole(lo)
        m['roll_hi'] = _int_if_whole(hi)
        m['variable'] = True
        m['min'] = unique_range_min(m['roll'], lo, hi, 80)
        kept.append(m)
    return kept, True


def fmt_num(v):
    v = float(v)
    return str(int(v)) if v.is_integer() else f"{v:g}"


def _norm_name(text):
    if not isinstance(text, str):
        return ''
    text = re.sub(r'[\u2018\u2019\u02bc\u201b\u2032]', "'", text)
    text = re.sub(r'[\u201c\u201d]', '"', text)
    text = re.sub(r'[\u2013\u2014]', '-', text)
    return re.sub(r'\s+', ' ', text).strip()


_KNOWN_TYPES_CACHE = [0.0, set()]
_KNOWN_UNIQUES_CACHE = [0.0, {}]


def _load_known_items():
    now = time.monotonic()
    if _KNOWN_TYPES_CACHE[0] > now and _KNOWN_TYPES_CACHE[1]:
        return _KNOWN_TYPES_CACHE[1], _KNOWN_UNIQUES_CACHE[1]
    try:
        data = request(TRADE + 'data/items', ttl=86400)
    except (ValueError, KeyError, TypeError, AttributeError):
        return set(), {}
    types = set()
    uniques = {}
    for g in data.get('result') or []:
        if not isinstance(g, dict):
            continue
        for e in g.get('entries') or []:
            if not isinstance(e, dict):
                continue
            if isinstance(e.get('type'), str) and e['type']:
                types.add(e['type'])
            if isinstance(e.get('name'), str) and e['name'] and (e.get('flags') or {}).get('unique'):
                uniques[_norm_name(e['name']).casefold()] = e['name']
    if types:
        _KNOWN_TYPES_CACHE[0] = now + 86400
        _KNOWN_TYPES_CACHE[1] = types
        _KNOWN_UNIQUES_CACHE[0] = now + 86400
        _KNOWN_UNIQUES_CACHE[1] = uniques
    return types, uniques


def known_base_types():
    """All valid base type strings from live /api/trade2/data/items (24h cached)."""
    return _load_known_items()[0]


def known_unique_names():
    """Map of normalized lowercase unique name -> canonical GGG name from live /data/items."""
    return _load_known_items()[1]


def magic_base_type(name):
    """Base type inside a magic item name ('Swift Urn Relic of Merit' -> 'Urn Relic'), or None."""
    padded = f' {_norm_name(name)} '
    return max((t for t in known_base_types() if f' {t} ' in padded), key=len, default=None)


def _sanitize_query_type(q, category=None):
    """Validate q['type'] and q['name'] against live /data/items right before every search."""
    t = q.get('type')
    if t:
        known = known_base_types()
        if known and t not in known:
            _last_http_diag.setdefault('recovery_steps', []).append(f"pre-flight dropped unknown type: {t}")
            _log('warning', f"ExileDeck pre-flight dropped unknown type={t!r} (not in /data/items)")
            q.pop('type', None)
            if not q.get('name') and category:
                tf = q.setdefault('filters', {}).setdefault('type_filters', {}).setdefault('filters', {})
                tf.setdefault('category', {'option': category})
    name = q.get('name')
    if name:
        u_map = known_unique_names()
        if u_map:
            key = _norm_name(name).casefold()
            if key in u_map:
                q['name'] = u_map[key]
            else:
                import difflib
                close = difflib.get_close_matches(key, list(u_map.keys()), n=1, cutoff=0.84)
                if close:
                    matched = u_map[close[0]]
                    _last_http_diag.setdefault('recovery_steps', []).append(f"pre-flight fuzzy-matched name: {name} -> {matched}")
                    _log('warning', f"ExileDeck pre-flight fuzzy-matched unique name {name!r} -> {matched!r}")
                    q['name'] = matched
                else:
                    _last_http_diag.setdefault('recovery_steps', []).append(f"pre-flight dropped unknown name: {name}")
                    _log('warning', f"ExileDeck pre-flight dropped unknown unique name={name!r} (not in /data/items)")
                    q.pop('name', None)
    return q


def unique_base_for(name, current_base=''):
    """Return a trade2 base type ONLY if the unique name exists on >1 distinct non-Runemastered base
    in /data/items AND current_base matches one of them. Otherwise return None (search by name alone)."""
    norm = _norm_name(name)
    if not norm:
        return None
    try:
        data = request(TRADE + 'data/items', ttl=86400)
    except (ValueError, KeyError, TypeError):
        return None
    bases = []
    for g in data.get('result') or []:
        for e in g.get('entries') or []:
            if not isinstance(e, dict):
                continue
            if _norm_name(e.get('name', '')) == norm and (e.get('flags') or {}).get('unique') and e.get('type'):
                if e['type'] not in bases:
                    bases.append(e['type'])
    distinct = {re.sub(r'^(?:Runemastered|Runeforged) ', '', b) for b in bases}
    if len(distinct) > 1:
        cur = _norm_name(current_base)
        if cur in bases:
            return cur
    return None


def unique_candidates(base):
    """Unique item names that use this base type, from the trade item list."""
    data = request(TRADE + 'data/items', ttl=86400)
    names = []
    for g in data.get('result') or []:
        for e in g.get('entries') or []:
            if not isinstance(e, dict) or not e.get('name'):
                continue
            if e.get('type') == base and (e.get('flags') or {}).get('unique') and e['name'] not in names:
                names.append(e['name'])
    return names


def parse(raw):
    raw = _clean_item_text(raw)
    if not valid(raw):
        raise ValueError(f"No item found. Select an English item and press {active_hotkey}.")
    parts = re.split(r'\n-{5,}\n', raw.strip())
    hdr_idx = next(
        (i for i, sec in enumerate(parts[:2]) if any(l.strip().startswith('Rarity: ') for l in sec.splitlines())),
        0,
    )
    header = [line.strip() for line in parts[hdr_idx].splitlines() if line.strip()]
    rarity_idx = next(i for i, line in enumerate(header) if line.startswith('Rarity: '))
    rarity = header[rarity_idx][8:].strip()
    names = [line.strip() for line in header[rarity_idx + 1:] if line.strip() and not _HEADER_NOISE_RE.match(line.strip())]
    if not names and hdr_idx + 1 < len(parts):
        # PoE2 can place "You cannot use this item. Its stats will be ignored" followed by -------- before the name.
        cand = [l.strip() for l in parts[hdr_idx + 1].splitlines() if l.strip() and not _HEADER_NOISE_RE.match(l.strip())]
        if 1 <= len(cand) <= 2 and not any(':' in l for l in cand):
            names = cand
    ic_line = next((l for l in header if l.startswith('Item Class: ')), '')
    item_class = ic_line[12:].strip() if ic_line else ''
    if names and (re.fullmatch(r'Uncut (Skill|Support|Spirit) Gem(?: \(Level \d+\))?', names[-1]) or
                  re.match(r'^(?:Skill|Support|Spirit|Meta) Gems?$', item_class)):
        rarity = 'Gem'
    # Socketables (runes, soul cores, idols) are "Item Class: Augment"; price them like currency.
    socketable = item_class == 'Augment'
    if socketable and rarity in ('Normal', 'Currency'):
        rarity = 'Currency'
    if rarity not in ['Rare', 'Magic', 'Unique', 'Normal', 'Currency', 'Gem'] or not names or len(names) > 2:
        raise ValueError("Use gear, a gem or currency.")
    if any(len(n) > 100 or not n.strip() for n in names):
        raise ValueError("Invalid item name.")
    if rarity in ('Normal', 'Magic', 'Rare', 'Unique'):
        names[-1] = re.sub(r'^(?:Superior|Exceptional) ', '', names[-1])
    item = dict(name=names[0], base=names[-1], rarity=rarity, mods=[])
    unidentified_unique = rarity == 'Unique' and 'Unidentified' in [l.strip() for l in raw.splitlines()]
    if unidentified_unique:
        item['unidentified'] = True
        item['base'] = names[-1]
        item['name'] = names[-1]
    if socketable:
        item['socketable'] = True
    stack_m = re.search(r'(?m)^Stack Size:\s*([\d,]+)\s*/\s*([\d,]+)', raw)
    if stack_m:
        item['stack'] = int(stack_m.group(1).replace(',', ''))
        item['stack_max'] = int(stack_m.group(2).replace(',', ''))
    if item_class in CATEGORIES:
        item['category'], item['category_label'] = CATEGORIES[item_class]
    if rarity == 'Magic' and item_class in FLASK_RELIC_CLASSES:
        base = magic_base_type(names[-1])
        if base:
            item['base'] = base
            item['magic_base'] = True
    ilvl_m = re.search(r'(?m)^Item Level:\s*(\d+)', raw)
    if ilvl_m:
        item['ilvl'] = int(ilvl_m[1])
        item['ilvl_min'] = search_ilvl(item)
    if 'Corrupted' in raw.splitlines():
        item['corrupted'] = True
    if rarity == 'Gem':
        item.update(gem_info(raw, names[-1]))
        item['name'] = item['base']
    elif rarity in ('Rare', 'Magic'):
        by_kind = load_stats()
        if not by_kind.get('explicit'):
            raise ValueError('Modifiers · No explicit stats returned.')
        mods, unmatched = parse_mods(parts, by_kind, item_class)
        item['mods'] = mods
        if unmatched:
            item['unmatched'] = unmatched
    elif unidentified_unique:
        pass
    elif rarity in ('Unique', 'Normal') and len(parts) > 1:
        has_mod_lines = any(
            line.strip() and not line.strip().startswith('{') and not META_LINE.match(line.strip())
            and not line.strip().startswith('"')
            for sec in parts[1:] for line in sec.splitlines()
        )
        if has_mod_lines:
            try:
                by_kind = load_stats()
                if by_kind.get('explicit'):
                    mods, unmatched = parse_mods(parts, by_kind, item_class)
                    item['mods'] = mods
                    if unmatched:
                        item['unmatched'] = unmatched
            except ValueError:
                pass
    if rarity not in ('Rare', 'Magic'):
        # The lower end of a unique's range is its worst possible roll, so it would not filter anything.
        for m in item['mods']:
            m.pop('tier_min', None)
            m.pop('tier_range', None)
    if rarity == 'Unique' and not unidentified_unique:
        item['mods'], advanced = unique_variable_mods(item['mods'])
        if advanced:
            item['advanced'] = True
            if item.get('unmatched'):
                item['unmatched'] = [u for u in item['unmatched'] if ADV_RANGE.search(u)]
                if not item['unmatched']:
                    del item['unmatched']
    if rarity in ('Rare', 'Magic', 'Unique', 'Normal') and item_class:
        item['item_class'] = item_class
        extras = ([] if unidentified_unique else pseudo_mods(item['mods'], allow_single=rarity in ('Rare', 'Magic'))) + property_filters(item, raw, item_class)
        if has_tier_min(item):
            add_pseudo_tier_min(extras, item['mods'])
        extras += empty_affix_filters(item, raw)
        if extras:
            item['extras'] = extras
    raise_tier_min(item)  # after the pseudo totals, which add up the plain lower ends
    return item


# poe.ninja PoE2 exchange categories that list socketables (verified against the live API).
SOCKETABLE_CATEGORIES = ('Runes', 'SoulCores', 'Idols')
# Other stackables are matched by name, so a lookup only requests the one category that can list them.
NINJA_NAME_CATEGORIES = tuple((category, re.compile(pattern)) for category, pattern in (
    ('Ritual', r"^Omen of |'s Saga$"),
    ('Essences', r'\bEssence\b'),
    ('Breach', r'\bCatalyst$|^Breach Splinter$|^Breachstone$'),
    ('Verisium', r"\bVerisium$| Alloy$| Starlit Ore$|'s Crest of "),
    ('Delirium', r'\bLiquid '),
    ('Abyss', r" (?:Collarbone|Jawbone|Rib|Cranium)$|^(?:Amanamu|Kurgal|Tecrod|Ulaman)'s Gaze$"),
    ('Expedition', r'\bFlux\b|^Expedition Logbook$'),
    ('Fragments', r"\bReliquary Key\b| Crisis Fragment$| Fate$| Signet$|^Simulacrum|Triskelion|^Origin "
                  r"|^(?:An Audience with the King|Breachlord Sac|Call of the Shadows|Head of the King"
                  r"|Kulemak's Invitation|Raven's Reflection)$"),
))


def ninja_category(name):
    return next((category for category, pattern in NINJA_NAME_CATEGORIES if pattern.search(name)), None)


def _ninja_overview(league, category):
    return request(NINJA+urlencode(dict(league=league,type=category),quote_via=quote))


def _ninja_quote(data, name):
    '''Return (ident, value in primary currency, rates) for an item name, or None.'''
    core = data.get('core') or {}
    if not isinstance(core.get('rates'),dict) or not core.get('primary'):
        return None
    ident = next((x.get('id') for x in (data.get('items') or [])+(core.get('items') or [])
                  if isinstance(x,dict) and x.get('name')==name),None)
    if not ident:
        return None
    rates = {**core['rates'],core['primary']:1}
    rates = {k:v for k,v in rates.items() if isinstance(v,(int,float)) and v>0}
    value = 1/rates[ident] if ident in rates else next(
        (x.get('primaryValue') for x in data.get('lines') or [] if isinstance(x,dict) and x.get('id')==ident),None)
    if not isinstance(value,(int,float)) or value <= 0:
        return None
    return ident, value, rates


def _quote_result(ident, value, rates, source):
    return dict(source=source,quotes=[quote_line(k,value*r) for k,r in rates.items() if k!=ident],rows=[f"{value*r:,.5g} {k}" for k,r in rates.items() if k!=ident])


def trade_name_quote(name, league, status='securable'):
    '''Fallback: lowest trade listings for an item searched by its base type name.'''
    q = _sanitize_query_type(dict(status={'option': status}, type=_norm_name(name), stats=[dict(type='and', filters=[])]))
    if not q.get('type'):
        return None
    search_url = TRADE + 'search/poe2/' + quote(league, safe='')
    try:
        result = request(search_url, dict(query=q, sort={'price': 'asc'}), 180)
    except ValueError as err:
        if 'HTTP 400' not in str(err):
            raise
        result, _ = _diagnose_400(search_url, q, err)
    ids = (result.get('result') or [])[:10]
    if not ids:
        return None
    url = TRADE + 'fetch/' + ','.join(ids) + '?' + urlencode({'query': result['id'], 'realm': 'poe2'})
    groups = defaultdict(list)
    for entry in request(url, ttl=180).get('result') or []:
        p = (entry or {}).get('listing', {}).get('price') if isinstance(entry, dict) else None
        if isinstance(p, dict) and p.get('currency') and isinstance(p.get('amount'), (int, float)) and p['amount'] > 0:
            groups[p['currency']].append(p['amount'])
    if not groups:
        return None
    return dict(source="Trade · lowest listings · median",
                quotes=[quote_line(k, median(v), v) for k, v in sorted(groups.items(), key=lambda x: -len(x[1]))],
                rows=[f"{median(v):g} {k}  ·  {min(v):g}–{max(v):g}  (n={len(v)})" for k, v in sorted(groups.items(), key=lambda x: -len(x[1]))],
                total=match_total(result), sample=sum(map(len, groups.values())))


def currency(name, league, socketable=False, status='securable'):
    categories = ('Currency',) + (SOCKETABLE_CATEGORIES if socketable else ())
    special = None if socketable else ninja_category(name)
    if special:
        categories = (special,) + categories
    saw_rates = False
    for category in categories:
        try:
            data = _ninja_overview(league, category)
        except (ValueError, KeyError, TypeError):
            continue
        core = data.get('core') if isinstance(data, dict) else None
        if isinstance(core, dict) and isinstance(core.get('rates'), dict) and core.get('primary'):
            saw_rates = True
        found = _ninja_quote(data, name) if isinstance(data, dict) else None
        if found:
            return _quote_result(*found, "poe.ninja · per unit")
    if socketable:
        try:
            fallback = trade_name_quote(name, league, status)
        except (ValueError, KeyError, TypeError):
            fallback = None
        if fallback:
            return fallback
        raise ValueError("No poe.ninja or trade quote for this rune and league.")
    if not saw_rates:
        raise ValueError("Currency · Missing exchange rates for this league.")
    raise ValueError("No poe.ninja currency quote for this item and league.")


def priority(mod):
    label = mod['label'].lower()
    for rank, phrases in enumerate((
        ('level of all',),
        ('movement speed',),
        ('to spirit', 'increased spirit'),
        ('rarity of items',),
        ('adds ', 'increased physical damage', 'increased spell damage', 'increased elemental damage', 'as extra '),
        ('critical',),
        ('attack speed', 'cast speed'),
        ('maximum life', 'maximum energy shield', 'maximum mana'),
        ('resistance',),
        ('to all attributes', 'to strength', 'to dexterity', 'to intelligence'),
        ('increased armour', 'increased evasion'),
    )):
        if any(phrase in label for phrase in phrases):
            return rank
    return 100


def mod_rank(mod):
    return (priority(mod), mod.get('kind', 'explicit') != 'explicit', mod.get('tier') or 99)


def parse_options(selected):
    if isinstance(selected, dict):
        mods = selected.get('mods', [])
        if isinstance(mods, dict):
            mod_ids = list(mods.keys())
            custom_mins = mods
        else:
            mod_ids = list(mods) if isinstance(mods, (list, tuple, set)) else []
            custom_mins = None
        percent = selected.get('percent', 80)
        if percent != 'tier' and (not isinstance(percent, (int, float)) or percent < 0 or percent > 100):
            percent = 80
        # Trade site names: securable = Instant Buyout, available = Instant Buyout and In Person.
        status = selected.get('status')
        if status not in ('securable', 'available', 'any'):
            status = 'available' if selected.get('instant_only') is False else 'securable'
        corrupted = selected.get('corrupted', 'any')
        if corrupted not in ('any', 'true', 'false'):
            corrupted = 'any'
        return dict(
            mod_ids=mod_ids,
            custom_mins=custom_mins,
            unique=selected.get('unique') if isinstance(selected.get('unique'), str) else None,
            percent=percent if percent == 'tier' else int(percent),
            tier_default=selected.get('tier_default') is not False,
            match_base=selected.get('match_base'),
            use_ilvl=bool(selected.get('use_ilvl', False)),
            corrupted=corrupted,
            status=status,
            auto_retry=selected.get('auto_retry') is not False,
            props=selected.get('props') if isinstance(selected.get('props'), dict) else None,
            pseudo=selected.get('pseudo') is not False,
            potential_quality=selected.get('potential_quality') is not False,
            potential_sockets=bool(selected.get('potential_sockets', False)),
            fractured=selected.get('fractured') if isinstance(selected.get('fractured'), list) else [],
        )
    mod_ids = list(selected) if isinstance(selected, (list, tuple, set)) else []
    return dict(
        mod_ids=mod_ids,
        custom_mins=None,
        unique=None,
        percent=80,
        tier_default=True,
        match_base=None,
        use_ilvl=False,
        corrupted='any',
        status='securable',
        auto_retry=True,
        props=None,
        pseudo=True,
        potential_quality=True,
        potential_sockets=False,
        fractured=[],
    )


def extra_roll(e, opts):
    if e['kind'] != 'property':
        return e.get('roll')
    if e['id'] == EQUIP_IDS['sockets']:
        return e['potential'] if opts.get('potential_sockets') else e['current']
    if opts.get('potential_quality', True) and e.get('scales'):
        return e.get('potential', e.get('roll'))
    return e.get('current', e.get('roll'))


def extra_bounds(item, opts, auto, percent, use_tier=False):
    """Selected pseudo/property filters -> {id: minimum}."""
    extras = item.get('extras') or []
    by_id = {e['id']: e for e in extras}
    chosen = {}
    if auto or opts.get('props') is None:
        for e in extras:
            if e['kind'] == 'pseudo':
                if opts.get('pseudo', True) and e.get('default'):
                    chosen[e['id']] = None
            elif e['id'] == EQUIP_IDS['sockets']:
                if e.get('default') or (opts.get('potential_sockets') and e.get('potential', 0) > 0):
                    chosen[e['id']] = None
            elif e.get('default'):
                chosen[e['id']] = None
    else:
        for ident in opts['props']:
            if ident in by_id:
                chosen[ident] = opts['props'][ident]
    out = {}
    for ident, custom in chosen.items():
        e = by_id[ident]
        roll = extra_roll(e, opts)
        if custom is not None and not auto:
            out[ident] = custom
        elif e['id'] == EQUIP_IDS['sockets'] or e.get('exact'):
            out[ident] = roll
        elif use_tier and 'tier_min' in e:
            out[ident] = e['tier_min']
        elif percent == 80 and roll == e.get('roll'):
            out[ident] = e['min']
        else:
            out[ident] = calc_min(roll, percent)
    return out


def plans(item, selected, auto):
    """Yield distinct queries in order of similarity, never changing league or rarity."""
    opts = parse_options(selected)
    is_rare_or_magic = item['rarity'] in ('Rare', 'Magic')
    if auto:
        status = opts['status']
        if is_rare_or_magic:
            ranked = sorted(item['mods'], key=mod_rank)
            if item.get('item_class') in FLASK_RELIC_CLASSES:
                # At most two affixes; a charm's implicit only repeats its base.
                mods = [m for m in ranked if m['kind'] != 'implicit']
            else:
                mods = ranked[:2]
        elif item['rarity'] == 'Unique':
            variable = [m for m in item['mods'] if m.get('variable')]
            notable = [m for m in variable if priority(m) < 100]
            mods = sorted(notable or variable, key=mod_rank)[:3]
        else:
            mods = []
        candidates = []
        if is_rare_or_magic and mods:
            start = 'tier' if opts['tier_default'] and has_tier_min(item) else 80
            candidates.append((mods, start, status))
            if len(mods) > 1:
                candidates.append(([min(mods, key=mod_rank)], 60, status))
            else:
                candidates.append(([], 0, status))
        else:
            candidates.append((mods, 80, status))
            if status != 'securable':
                candidates.append((mods, 80, 'any'))
            if item['rarity'] == 'Unique' and mods:
                candidates.append(([], 0, status))
                if status != 'securable':
                    candidates.append(([], 0, 'any'))
        if not opts['auto_retry']:
            candidates = candidates[:1]
    else:
        mods = [m for m in item['mods'] if m['id'] in opts['mod_ids']]
        candidates = [(mods, opts['percent'], opts['status'])]

    seen = set()
    extras_by_id = {e['id']: e for e in item.get('extras') or []}
    for chosen, percent, status in candidates:
        use_tier = percent == 'tier' and has_tier_min(item)
        if percent == 'tier':
            percent = 80  # for everything without a tier, such as item properties
        bounds = {}
        extra_sel = extra_bounds(item, opts, auto, percent, use_tier)
        if not auto and opts['custom_mins'] is not None:
            for ident in opts['mod_ids']:
                if ident in extras_by_id and ident not in extra_sel:
                    extra_sel[ident] = opts['custom_mins'].get(ident)
        if not auto and opts.get('props') is None:
            picked = set(opts['mod_ids'])
            for ident in list(extra_sel):
                e = extras_by_id.get(ident)
                if e and e['kind'] == 'pseudo' and ident not in picked and picked.intersection(e.get('sources', [])):
                    del extra_sel[ident]
        covered = set()
        for ident in extra_sel:
            e = extras_by_id.get(ident)
            if e and e['kind'] == 'pseudo':
                covered.update(e.get('sources', []))
        chosen = [m for m in chosen if m['id'] not in covered and m['id'] not in extras_by_id]
        for m in chosen:
            if not auto and opts['custom_mins'] is not None and m['id'] in opts['custom_mins']:
                bounds[m['id']] = opts['custom_mins'][m['id']]
            elif use_tier and 'tier_min' in m:
                bounds[m['id']] = m['tier_min']
            elif m.get('variable'):
                bounds[m['id']] = unique_range_min(m.get('roll'), m['roll_lo'], m['roll_hi'], percent)
            elif is_range_mod(m):
                bounds[m['id']] = range_query_min(m['lo'], m['hi'], percent)
            elif percent == 80 and 'min' in m:
                bounds[m['id']] = m['min']
            else:
                bounds[m['id']] = calc_min(m.get('roll'), percent)
        bounds.update(extra_sel)
        if auto:
            use_base = bool(item.get('magic_base')) or not (is_rare_or_magic and bounds and item.get('category'))
        elif opts['match_base'] is not None:
            use_base = bool(opts['match_base']) or not item.get('category')
        else:
            use_base = True
        use_ilvl = False if auto else (opts['use_ilvl'] and bool(item.get('ilvl')))
        if auto:
            # A corrupted item can no longer be crafted on, so it does not price a clean exceptional one.
            corrupted = 'false' if item.get('exceptional') and not item.get('corrupted') else 'any'
        else:
            corrupted = opts['corrupted']
        key = (status, use_base, use_ilvl, corrupted, tuple(sorted((k, v) for k, v in bounds.items())))
        if key in seen:
            continue
        seen.add(key)
        if is_rare_or_magic:
            if bounds:
                pct_txt = " · Tier min" if use_tier else f" · {percent}%" if percent > 0 else ""
                match = f"{len(bounds)} mod{'s' if len(bounds) > 1 else ''}{pct_txt}"
            else:
                match = "Base only" if use_base else f"Any {item.get('category_label', item['base'])}"
        elif item['rarity'] == 'Gem':
            match = 'Same gem'
        else:
            if item['rarity'] == 'Unique':
                match = f"Unique · {len(bounds)} mod{'s' if len(bounds) > 1 else ''}" if bounds else 'Same unique'
            else:
                match = "Exceptional base" if any(extras_by_id.get(i, {}).get('exceptional') for i in bounds) else "Same base"
        if status == 'any':
            match = "Offline possible · " + match
        step_opts = dict(match_base=use_base, use_ilvl=use_ilvl, corrupted=corrupted, status=status,
                         percent='tier' if use_tier else percent,
                         pseudo=opts.get('pseudo', True), potential_quality=opts.get('potential_quality', True),
                         potential_sockets=opts.get('potential_sockets', False),
                         fractured=[m['id'] for m in chosen if not auto and m.get('fractured_id')
                                    and m['id'] in opts['fractured']])
        yield status, bounds, match, step_opts


def _format_trade_mod(m):
    tier = ''
    if isinstance(m, dict):
        text = str(m.get('description') or m.get('text') or '')
        mods_meta = m.get('mods')
        if isinstance(mods_meta, list) and mods_meta and isinstance(mods_meta[0], dict):
            t = mods_meta[0].get('tier')
            if t:
                tier = f'[{t}] '
    else:
        text = str(m or '')
    text = re.sub(r'\[(?:[^\]|]*\|)?([^\]]+)\]', r'\1', text).strip()
    return (tier + text) if text else ''


def summarize_listed_item(it):
    if not isinstance(it, dict):
        return {}
    name = (it.get('name') or '').strip()
    base = (it.get('baseType') or it.get('typeLine') or '').strip()
    if not name:
        name = base
    props = []
    for prop in (it.get('properties') or []):
        if not isinstance(prop, dict):
            continue
        pname = re.sub(r'\[(?:[^\]|]*\|)?([^\]]+)\]', r'\1', (prop.get('name') or '').strip())
        vals = prop.get('values') or []
        if pname and vals and isinstance(vals[0], list) and vals[0]:
            v = str(vals[0][0]).strip()
            if v and any(k in pname for k in ('Armour', 'Evasion', 'Energy Shield', 'Spirit', 'Damage', 'Critical', 'Attacks', 'Block', 'Quality', 'Level')):
                # Four values keep the card compact; attack speed comes last and is always kept.
                if len(props) < 4 or pname == 'Attacks per Second':
                    props.append(f"{pname}: {v}")
    out = {}
    if name:
        out['item_name'] = name
    if base:
        out['base'] = base
    if isinstance(it.get('ilvl'), int) and it['ilvl'] > 0:
        out['ilvl'] = it['ilvl']
    if it.get('corrupted'):
        out['corrupted'] = True
    if it.get('sockets'):
        out['sockets'] = len(it['sockets'])
    if props:
        out['props'] = props
    implicits = [s for s in (_format_trade_mod(m) for m in (it.get('implicitMods') or [])) if s][:3]
    runes = [s for s in (_format_trade_mod(m) for m in (it.get('runeMods') or []) + (it.get('enchantMods') or [])) if s][:3]
    fractured = [s for s in (_format_trade_mod(m) for m in (it.get('fracturedMods') or [])) if s][:3]
    explicits = [s for s in (_format_trade_mod(m) for m in (it.get('explicitMods') or []) + (it.get('desecratedMods') or [])) if s][:8]
    if implicits:
        out['implicits'] = implicits
    if runes:
        out['runes'] = runes
    if fractured:
        out['fractured'] = fractured
    if explicits:
        out['explicits'] = explicits
    return out


COMMON_PRICE_CURRENCIES = ('chaos', 'exalted', 'divine')
LOW_PRICE_CURRENCIES = ('aug', 'regal', 'transmute')


def likely_price_fixed(priced):
    """Most listings priced in odd currencies (price-fixing), following Exiled Exchange 2's rule."""
    if len(priced) < 4:
        return False
    common = 0
    for currency, amount in priced:
        if currency in COMMON_PRICE_CURRENCIES or (currency in LOW_PRICE_CURRENCIES and amount < 30):
            common += 1
    return (len(priced) - common) * 2 > len(priced)


def _diagnose_400(search_url, q, orig_err):
    """On HTTP 400, drop one optional filter group at a time to identify the culprit and recover results."""
    import copy
    attempts = []
    if q.get('name') and q.get('type'):
        q2 = copy.deepcopy(q); q2.pop('type', None)
        attempts.append(('base type', q2))
    eq = (q.get('filters') or {}).get('equipment_filters', {}).get('filters') or {}
    if eq:
        q2 = copy.deepcopy(q); q2['filters'].pop('equipment_filters', None)
        label = f"equipment.{next(iter(eq))}" if len(eq) == 1 else 'equipment_filters'
        attempts.append((label, q2))
    stat_filters = ((q.get('stats') or [{}])[0].get('filters')) or []
    if any(str(f.get('id', '')).startswith('pseudo.') for f in stat_filters):
        q2 = copy.deepcopy(q)
        q2['stats'][0]['filters'] = [f for f in stat_filters if not str(f.get('id', '')).startswith('pseudo.')]
        attempts.append(('pseudo filters', q2))
    if any(not str(f.get('id', '')).startswith('pseudo.') for f in stat_filters):
        q2 = copy.deepcopy(q)
        q2['stats'][0]['filters'] = [f for f in stat_filters if str(f.get('id', '')).startswith('pseudo.')]
        attempts.append(('stat filters', q2))
    if (q.get('filters') or {}).get('misc_filters') or ((q.get('filters') or {}).get('type_filters', {}).get('filters') or {}).get('ilvl'):
        q2 = copy.deepcopy(q)
        q2['filters'].pop('misc_filters', None)
        q2['filters'].get('type_filters', {}).get('filters', {}).pop('ilvl', None)
        attempts.append(('misc/ilvl filters', q2))
    for culprit, q_try in attempts[:4]:
        try:
            res = request(search_url, dict(query=q_try, sort={'price': 'asc'}), 180)
            note = f"HTTP 400 · dropped rejected filter: {culprit}"
            _last_http_diag.setdefault('recovery_steps', []).append(f"drop {culprit} -> OK")
            _log('warning', f"ExileDeck 400 recovered: {note}")
            return res, note
        except ValueError as e2:
            _last_http_diag.setdefault('recovery_steps', []).append(f"drop {culprit} -> {str(e2)[:60]}")
            if 'HTTP 400' not in str(e2):
                raise orig_err
            continue
    raise orig_err


def trade_rows(item, league, status, bounds, opts=None):
    opts = opts or {}
    filters = []
    equipment = {}
    negated = {m['id'] for m in item['mods'] if m.get('negated')}
    fractured = {m['id']: m for m in item.get('mods') or [] if m['id'] in opts.get('fractured', ())}
    for stat, minimum in bounds.items():
        if stat == QUALITY_ID:
            continue
        if stat.startswith('equipment.'):
            if minimum is not None and minimum > 0:
                equipment[stat.split('.', 1)[1]] = {'min': minimum}
            continue
        f = dict(id=stat)
        if stat in fractured:
            f['id'] = fractured[stat]['fractured_id']
            minimum = fractured_min(fractured[stat], minimum)
        if minimum is not None:
            f['value'] = {'max': -minimum} if stat in negated else {'min': minimum}
        filters.append(f)
    type_f = {'rarity': {'option': item['rarity'].lower()}}
    # Magic item names include prefix/suffix (not valid trade2 base types); search by category when known.
    base_known = item['rarity'] != 'Magic' or item.get('magic_base')
    use_base = (opts.get('match_base', True) and base_known) or not item.get('category')
    q = dict(status={'option': status}, stats=[dict(type='and', filters=filters)])
    if item['rarity'] == 'Unique':
        u_type = unique_base_for(item['name'], item['base'])
        if u_type:
            q['type'] = u_type
    elif use_base or item['rarity'] == 'Gem':
        q['type'] = _norm_name(item['base'])
    else:
        type_f['category'] = {'option': item['category']}
    if bounds.get(QUALITY_ID):
        type_f['quality'] = {'min': bounds[QUALITY_ID]}
    if opts.get('use_ilvl') and item.get('ilvl'):
        type_f['ilvl'] = {'min': search_ilvl(item)}
    q['filters'] = {'type_filters': {'filters': type_f}}
    if equipment:
        q['filters']['equipment_filters'] = {'filters': equipment}
    if opts.get('corrupted') in ('true', 'false'):
        q['filters']['misc_filters'] = {'filters': {'corrupted': {'option': opts['corrupted']}}}
    if item['rarity'] == 'Gem':
        q['filters'] = gem_filters(item)
    if item['rarity'] == 'Unique':
        q['name'] = _norm_name(item['name'])
    _sanitize_query_type(q, category=item.get('category'))
    has_category = 'category' in (q['filters'].get('type_filters') or {}).get('filters', {})
    if not (q.get('type') or q.get('name') or has_category):
        raise ValueError(f"{item['name']} is not in the trade item list, so it can't be priced.")
    search_url = TRADE + 'search/poe2/' + quote(league, safe='')
    retry_note = None
    try:
        result = request(search_url, dict(query=q, sort={'price': 'asc'}), 180)
    except ValueError as err:
        if 'HTTP 400' not in str(err):
            raise
        _log('warning', f"ExileDeck search HTTP 400 full query: {json.dumps(q)[:800]}")
        result, retry_note = _diagnose_400(search_url, q, err)
    ids = result['result'][:10]
    summary = dict(total=match_total(result), sample=0, quotes=[], rows=[], listings=[])
    summary['search'] = dict(league=league, id=result['id']) if result.get('id') else None
    if retry_note:
        summary['warning'] = retry_note
    if not ids:
        return summary
    url = TRADE + 'fetch/' + ','.join(ids) + '?' + urlencode({'query': result['id'], 'realm': 'poe2'})
    groups = defaultdict(list)
    listings = []
    priced = []
    for entry in request(url, ttl=180)['result']:
        if not isinstance(entry, dict) or not isinstance(entry.get('listing'), dict):
            continue
        p = entry['listing'].get('price')
        if isinstance(p, dict) and p.get('currency') and isinstance(p.get('amount'), (int, float)) and p['amount'] > 0:
            groups[p['currency']].append(p['amount'])
            priced.append((p['currency'], p['amount']))
            account = entry['listing'].get('account')
            seller = account.get('name') if isinstance(account, dict) else None
            row = dict(
                **coin(p['currency']),
                amount=f"{p['amount']:,.5g}",
                age=relative_time(entry['listing'].get('indexed', '')),
            )
            row.update(summarize_listed_item(entry.get('item')))
            same = None
            if seller:
                same = next((l for l in listings if l.get('_seller') == seller and l.get('_price') == (p['currency'], p['amount'])), None)
            if same is not None:
                same['count'] = same.get('count', 1) + 1
                continue
            if seller:
                row['_seller'] = seller
                row['_price'] = (p['currency'], p['amount'])
            if len(listings) < 10:
                listings.append(row)
    for row in listings:
        row.pop('_seller', None)
        row.pop('_price', None)
    if likely_price_fixed(priced):
        summary['price_fixed'] = True
    summary['sample'] = sum(map(len, groups.values()))
    summary['quotes'] = [quote_line(k, median(v), v) for k, v in sorted(groups.items(), key=lambda x: -len(x[1]))]
    summary['rows'] = [f"{median(v):g} {k}  ·  {min(v):g}–{max(v):g}  (n={len(v)})"
                       for k, v in sorted(groups.items(), key=lambda x: -len(x[1]))]
    summary['listings'] = listings
    return summary


def format_mod_bound(mod, minimum):
    if minimum is None:
        return mod['label']
    if mod['label'].count('#') == 0 and len(re.findall(r'\d+(?:\.\d+)?', mod['label'])) >= 2 and ' to ' in mod['label'].lower():
        if is_range_mod(mod):
            if mod.get('tier_range') and minimum == mod['tier_min']:
                a, b = mod['tier_range']
            else:
                a, b = scaled_range(mod['lo'], mod['hi'], range_scale_for_min(mod['lo'], mod['hi'], minimum))
            return f"{mod['label']} · min {a} to {b} (avg ≥ {minimum})"
        return f"Avg ≥ {minimum} · {mod['label']}"
    text = 'Min ' + re.sub(r'\d+(?:\.\d+)?', str(minimum), mod['label'], count=1)
    if mod.get('range_text'):
        text += ' · roll ' + mod['range_text']
    return text


def format_extra_bound(e, minimum, opts):
    text = e['label']
    if e['kind'] == 'property':
        roll = extra_roll(e, opts)
        if e['id'] == EQUIP_IDS['sockets']:
            text = f"Augment Sockets: {roll}" + (' (potential)' if opts.get('potential_sockets') else '')
        else:
            name = e['label'].split(':')[0]
            text = f"{name}: {roll}"
            if opts.get('potential_quality', True) and e.get('scales') and roll != e.get('current'):
                text += ' (at 20% quality)'
    return text if minimum is None else f"{text} · ≥ {minimum}"


def _amount(text):
    try:
        return float(str(text).replace(',', ''))
    except ValueError:
        return None


def add_stack_value(result, item):
    """Value of the held stack and of a full stack, from per-unit quotes."""
    have, full = item.get('stack'), item.get('stack_max')
    if not have or not result.get('quotes'):
        return
    if 'per unit' not in str(result.get('source', '')):
        return
    rows = []
    for q in result['quotes']:
        unit = _amount(q.get('amount'))
        if unit is None:
            continue
        row = dict(q)
        row['have'] = f"{unit * have:,.4g}"
        if full:
            row['full'] = f"{unit * full:,.4g}"
        rows.append(row)
    if rows:
        result['stack'] = dict(have=have, full=full, rows=rows)


def price(item, league, selected, auto=False):
    if league not in leagues():
        raise ValueError("Refresh the league list.")
    if item.get('unidentified'):
        opts = parse_options(selected)
        try:
            candidates = unique_candidates(item['base'])
        except (ValueError, KeyError, TypeError):
            candidates = []
        chosen = opts.get('unique')
        if chosen and chosen in candidates:
            item = dict(item, name=chosen)
        elif len(candidates) == 1:
            item = dict(item, name=candidates[0])
        elif not candidates:
            raise ValueError(f"No unique is listed for {item['base']} on trade.")
        else:
            return dict(choose=candidates, item_name=item['base'], source='Unidentified unique',
                        match='Pick the unique', sample=0, quotes=[], rows=[], listings=[],
                        bounds={}, details=[f'{len(candidates)} uniques use this base'])
        item['identified_as'] = item['name']
    if item['rarity'] == 'Currency':
        result = currency(item['name'], league, bool(item.get('socketable')), parse_options(selected)['status'])
        add_stack_value(result, item)
        return result
    for attempt, (status, bounds, match, step_opts) in enumerate(plans(item, selected, auto), 1):
        summary = trade_rows(item, league, status, bounds, step_opts)
        scope = item['base'] if (step_opts['match_base'] or not item.get('category')) else f"Any {item.get('category_label', item['base'])}"
        if summary['rows']:
            details = item.get('details', [])[:]
            for m in item['mods']:
                if m['id'] in bounds:
                    if m['id'] in step_opts['fractured']:
                        details.append(format_mod_bound(m, fractured_min(m, bounds[m['id']])) + ' · fractured only')
                    else:
                        details.append(format_mod_bound(m, bounds[m['id']]))
            for e in item.get('extras') or []:
                if e['id'] in bounds:
                    details.append(format_extra_bound(e, bounds[e['id']], step_opts))
            if item['rarity'] == 'Unique' and not bounds:
                details.append('Variable rolls' if item.get('advanced') else 'All rolls and variants')
            if item.get('identified_as'):
                details.insert(0, 'Unidentified · priced as ' + item['identified_as'])
            if item['rarity'] in ('Rare', 'Magic') and not bounds:
                details.append('Reference only · modifiers ignored')
            if summary.get('warning'):
                details.insert(0, summary['warning'])
            return dict(
                source="Trade · lowest listings · median",
                identified_as=item.get('identified_as'),
                **summary,
                match=match,
                details=details,
                bounds=bounds,
                attempts=attempt,
                automatic=auto,
                scope=scope,
                filters=step_opts,
            )
    if auto:
        return dict(
            match=match,
            details=item.get('details', []),
            error=f"No priced matches for {item['base']} in {league} after {attempt} search{'es' if attempt > 1 else ''}.",
            automatic=True,
            attempts=attempt,
            # Without retries the searched filters stay selected, so they can be loosened by hand.
            bounds={} if parse_options(selected)['auto_retry'] else bounds,
            total=summary["total"],
            search=summary["search"],
            sample=0,
            scope=scope,
            filters=step_opts,
        )
    return dict(
        match=match,
        error="No priced matches for this selection.",
        automatic=False,
        bounds=bounds,
        total=summary["total"],
        search=summary["search"],
        sample=0,
        scope=scope,
        filters=step_opts,
    )


def run(action, raw, league, selected):
    if action in ('auto', 'price'):
        _last_http_diag.clear()
    try:
        if action == 'diagnostics':
            return diagnostics(league)
        if action == 'leagues':
            return league_info()
        if action == 'gems':
            return dict(gems=gem_names())
        if action == 'read':
            return dict(item=parse(raw), raw=raw)
        if action in ('auto', 'price'):
            res = price(parse(raw), league, selected, auto=action == 'auto')
            if isinstance(res, dict) and res.get('error'):
                _record_error_report(action, raw, league, res['error'])
            return res
    except ValueError as e:
        msg = str(e) if not isinstance(e, json.JSONDecodeError) else 'Invalid market response.'
        if action in ('auto', 'price', 'read'):
            _record_error_report(action, raw, league, msg)
        return dict(error=msg)
    except (OSError, KeyError, TypeError, IndexError, AttributeError, ZeroDivisionError, StopIteration) as e:
        msg = f"{action} · Unexpected data ({type(e).__name__}). Run Test connection."
        if action in ('auto', 'price', 'read'):
            _record_error_report(action, raw, league, msg)
        return dict(error=msg)
    return dict(error='Unknown action.')


def reward_prices(rows, league):
    """Per-stack prices, compared in divine equivalents. No screenshot goes online."""
    if league not in leagues():
        raise ValueError("Verify the selected league.")
    categories=['Currency']
    names=' '.join(r.get('name','').lower() for r in rows)
    if any(k in names for k in ('rune','aldur','legacy','saga','boon','tending','carnage','thrud','katla','kolr','astrid','serle','sidereus','cadigan')):
        categories.append('Runes')
    for hint,category in [('alloy','Verisium'),('flux','Expedition'),('uncut','UncutGems')]:
        if hint in names:
            categories.append(category)
    def norm(name):
        return re.sub('[^a-z0-9]','',name.lower())
    values={'divineorb':1.0}
    rate=None
    problems=[]
    for category in categories:
        try:
            d=request(NINJA+urlencode(dict(league=league,type=category),quote_via=quote),ttl=300)
            core=d['core']
            if core.get('primary')!='divine':
                problems.append(category)
                continue
            rate=core.get('rates',{}).get('exalted') or rate
            for key,amount in core.get('rates',{}).items():
                if isinstance(amount,(float,int)) and amount>0:
                    values[norm(key+' Orb')]=1/amount
            lookup={a['id']:a['name'] for a in d['items']}
            for entry in d['lines']:
                v=entry.get('primaryValue')
                if entry.get('id') in lookup and isinstance(v,(int,float)) and v>0:
                    values[norm(lookup[entry['id']])]=v
        except (ValueError,KeyError,TypeError,AttributeError):
            problems.append(category)
    out=[]
    for row in rows:
        name=row.get('name','Unread')[:90]
        count=row.get('stack',1)
        unit=values.get(norm(name))
        value=unit*count if unit and isinstance(count,int) and 1<=count<=999 else None
        price='N/A'
        if value:
            price=f"{value:.3g} div" if value>=1 or not rate else f"{value*rate:.3g} ex"
        currency='divine' if value and (value>=1 or not rate) else 'exalted'
        out.append(dict(box=row['box'],name=name,stack=count,price=price,value=value,
                        coin=coin(currency) if value else None))
    maximum=max((r['value'] or 0 for r in out),default=0)
    for row in out:
        row['best']=bool(maximum and row['value']==maximum)
    return dict(entries=out,warning="No feed: "+', '.join(problems) if problems else '')


def shot_dirs():
    from pathlib import Path
    candidates=[]
    for raw_home in (os.getenv('DECKY_USER_HOME'), str(Path.home()), '/home/deck'):
        if raw_home:
            h=Path(raw_home)
            candidates.extend([h/'.local/share/Steam/userdata', h/'.steam/steam/userdata'])
    seen=set()
    roots=[]
    for root in candidates:
        if root.is_dir():
            resolved=root.resolve()
            if resolved not in seen:
                seen.add(resolved)
                roots.append(resolved)
    poe2={folder.resolve() for root in roots for folder in root.glob('*/760/remote/2694490/screenshots')
          if folder.is_dir()}
    if poe2:
        return poe2
    return {folder.resolve() for root in roots for folder in root.glob('*/760/remote/*/screenshots')
            if folder.is_dir()}


def newest_shot(since):
    latest=None
    for folder in shot_dirs():
        try:
            entries=list(folder.iterdir())
        except OSError:
            continue
        for file in entries:
            if file.suffix.lower() not in ('.jpg','.jpeg','.png') or file.is_symlink():
                continue
            try:
                st=file.stat()
            except OSError:
                continue
            if st.st_mtime_ns>since and (not latest or st.st_mtime_ns>latest[0]):
                latest=(st.st_mtime_ns,file)
    return latest


async def monitor(plugin):
    import decky
    while True:
        await asyncio.sleep(.45)
        if not plugin.enabled:
            continue
        try:
            shot=await asyncio.to_thread(newest_shot,plugin.since)
            if not shot or not plugin.enabled or shot[0]<=plugin.since:
                continue
            plugin.since=max(time.time_ns(),shot[0])
            # Wait for Steam to finish writing the screenshot file.
            prev_size=-1
            for _ in range(10):
                await asyncio.sleep(.15)
                if not plugin.enabled or shot[1].is_symlink():
                    break
                cur_size=shot[1].stat().st_size
                if cur_size>0 and cur_size==prev_size:
                    break
                prev_size=cur_size
            if not plugin.enabled or shot[1].is_symlink():
                continue
            size=shot[1].stat().st_size
            if not 0<size<12*1024*1024:
                plugin.last='Screenshot size unsupported.'
                continue
            plugin.frame=await asyncio.to_thread(shot[1].read_bytes)
            plugin.serial+=1
            plugin.last='Reading Runeshape rewards…'
            generation=plugin.begin_busy()
            await decky.emit('screenshot',plugin.serial,len(plugin.frame),generation)
        except OSError:
            plugin.last='Cannot read Steam screenshot.'



WAYSTONE_MARK_SECONDS = 12


def clean_mod_line(line):
    line = ADV_RANGE.sub('', line)
    return re.sub(r'\s*[—-]\s*Unscalable Value\s*$', '', line).strip()


def _ocr_key(text):
    return _danger_key(str(text or ''))


def _similar(a, b):
    import difflib
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def locate_mods(mods, lines):
    """Find each waystone mod among OCR lines ({text, box}). Returns boxes by mod index and the tooltip extent."""
    ocr = []
    for l in lines:
        if not isinstance(l, dict) or not isinstance(l.get('box'), list) or len(l['box']) != 4:
            continue
        try:
            box = [float(v) for v in l['box']]
        except (TypeError, ValueError):
            continue
        ocr.append(dict(key=_ocr_key(l.get('text')), box=box))
    keys = [_danger_key(m) for m in mods]
    # Anchor on the tooltip: the OCR line that best matches any mod, then prefer lines in the same column.
    best = None
    for i, key in enumerate(keys):
        for j, o in enumerate(ocr):
            score = _similar(key, o['key'])
            if score >= 0.75 and (best is None or score > best[0]):
                best = (score, j)
    boxes = {}
    used = set()
    anchor_x = None
    if best is not None:
        anchor_x = ocr[best[1]]['box'][0]
    for i, key in enumerate(keys):
        cand = None
        for j, o in enumerate(ocr):
            if j in used:
                continue
            score = _similar(key, o['key'])
            if anchor_x is not None and abs(o['box'][0] - anchor_x) > 0.12:
                score -= 0.15
            if score >= 0.72 and (cand is None or score > cand[0]):
                cand = (score, j)
        if cand:
            used.add(cand[1])
            boxes[i] = ocr[cand[1]]['box']
    tooltip = None
    if boxes:
        xs0 = min(b[0] for b in boxes.values()); ys0 = min(b[1] for b in boxes.values())
        xs1 = max(b[2] for b in boxes.values()); ys1 = max(b[3] for b in boxes.values())
        tooltip = [xs0, ys0, xs1, ys1]
    return dict(boxes=boxes, tooltip=tooltip)


class Plugin:
    enabled=False
    serial=0
    frame=b''
    panel=None
    timer=None
    last=''
    history=[]
    since=0

    ui_generation=0
    busy_generation=None
    busy_until=0.0
    dismissed_at=None
    modal_open=False

    def begin_busy(self):
        """Mark a check/scan as in progress; returns the generation it belongs to."""
        self.busy_generation=self.ui_generation
        self.busy_until=time.monotonic()+UI_BUSY_TIMEOUT
        return self.ui_generation

    def end_busy(self, generation=None):
        if generation is None or generation==self.busy_generation:
            self.busy_generation=None

    def dismiss(self):
        """Hotkey pressed while our UI is visible or loading: close it and drop pending results."""
        self.ui_generation+=1
        self.busy_generation=None
        self.modal_open=False
        self.dismissed_at=time.monotonic()
        self.hide()

    def hide(self):
        if self.timer:
            self.timer.cancel()
            self.timer=None
        if self.panel:
            self.panel.close()
            self.panel=None

    def display(self,rows,title,subtitle,duration=10,card=None):
        self.hide()
        try:
            from dqpanel import Panel
            self.panel=Panel()
            self.panel.draw(rows,title,subtitle,card)
            self.timer=asyncio.get_running_loop().call_later(duration,self.hide)
        except (OSError,RuntimeError,ImportError,AttributeError,ValueError):
            self.hide()
            self.last='Overlay unavailable. See results below.'

    async def settings(self,enabled):
        if isinstance(enabled,bool) and self.enabled!=enabled:
            self.since=time.time_ns()
            self.enabled=enabled
            self.serial+=1
            self.frame=b''
            self.last='Watching Steam screenshots (Steam + R1)…' if enabled else ''
            self.history=[]
            self.hide()
            mon=getattr(self,'monitor',None)
            if enabled:
                if not mon or mon.done():
                    self.monitor=asyncio.create_task(monitor(self))
            elif mon:
                mon.cancel()
                self.monitor=None
        return dict(enabled=self.enabled,history=self.history,last=self.last)

    async def chunk(self,serial,offset):
        import base64
        if serial==self.serial and isinstance(offset,int) and offset>=0:
            part=self.frame[offset:offset+262144]
            if offset+len(part)>=len(self.frame):
                self.frame=b''
            return base64.b64encode(part).decode('ascii')
        return ''

    async def asset_chunk(self,name,offset):
        import base64
        from pathlib import Path
        if name not in ('core.js','eng.bin') or not isinstance(offset,int) or offset<0:
            return ''
        base=Path(__file__).resolve().parent
        path=next((p for p in (base/'dist'/'assets'/name, base/'assets'/name) if p.is_file()), None)
        if not path:
            return ''
        def read_part():
            with open(path,'rb') as f:
                f.seek(offset)
                return f.read(262144)
        part=await asyncio.to_thread(read_part)
        return base64.b64encode(part).decode('ascii') if part else ''

    async def set_waystone_off(self, disabled):
        self.waystone_off = [x for x in disabled if isinstance(x, str)] if isinstance(disabled, list) else []
        return self.waystone_off

    def show_waystone_card(self, raw, generation=None):
        """Draw the Waystone danger/safe card immediately from copied text (before any OCR)."""
        touch_activity()
        self.copied = raw
        disabled = getattr(self, 'waystone_off', None) or []
        check = waystone_check(raw, disabled)
        if not check['dangers']:
            fallback = dict(box=None, title='Waystone · ' + (check['name'] or 'Safe'),
                            lines=[], empty='No dangerous mods', safe=True)
        else:
            fallback = dict(box=None, title='Waystone danger · ' + (check['name'] or 'Waystone'),
                            lines=[dict(text=clean_mod_line(d['line']), level=d['level']) for d in check['dangers']])
        self.hide()
        try:
            from dqpanel import Panel
            self.panel = Panel()
            self.panel.draw_marks([], fallback)
            self.timer = asyncio.get_running_loop().call_later(WAYSTONE_MARK_SECONDS, self.hide)
        except (OSError, RuntimeError, ImportError, AttributeError, ValueError) as e:
            _log('warning', f"ExileDeck waystone instant overlay failed: {e}")
            self.hide()
            self.last = f'Waystone overlay failed: {type(e).__name__}'
            self.display([], 'Waystone', f'Waystone overlay failed ({type(e).__name__}).', 6)
            return False
        n = len(check['dangers'])
        self.last = f"Waystone check · {n} dangerous mod{'s' if n!=1 else ''}"
        return True

    async def scan_waystone_ocr(self, display_name, raw, generation, cx=0.5, cy=0.5):
        """Background frame capture for in-place Waystone highlights; the instant card is already visible."""
        import decky
        self.display_name = display_name
        self.copied = raw
        data = await asyncio.to_thread(capture_frame, display_name)
        if not ui_current(self, generation) or not data:
            self.end_busy(generation)
            return False
        self.frame = data
        self.serial += 1
        mod_count = len(waystone_mods(raw))
        await decky.emit('waystone_ocr', self.serial, len(self.frame), generation, cx, cy, mod_count)
        return True

    async def scan_runeshape(self,display_name=None,generation=None):
        import decky
        touch_activity()
        if generation is None:
            generation=self.begin_busy()
        self.hide()
        self.display_name=display_name
        self.copied=None
        self.last='Capturing Runeshape screen…'
        data=await asyncio.to_thread(capture_frame,display_name)
        if not ui_current(self, generation):
            return False
        if not data:
            self.last='Direct capture unavailable. Enable Steam + R1 fallback below.'
            self.display([],'Runeshape','Direct capture unavailable. Enable Steam + R1 fallback in ExileDeck.',6)
            self.end_busy(generation)
            return False
        self.frame=data
        self.serial+=1
        self.last='Reading Runeshape rewards…'
        await decky.emit('screenshot',self.serial,len(self.frame),generation)
        return True

    async def rune_context(self,serial,generation=None):
        """F10 found no Runeshape list: copy the hovered item (like F9) and say whether it is a Waystone."""
        if serial!=self.serial or not ui_current(self, generation):
            return dict(waystone=False, stale=True)
        raw=''
        try:
            screen=Hotkey(getattr(self,'display_name',None) or os.getenv('DISPLAY',':0'))
            try:
                raw=await asyncio.to_thread(screen.scan, screen.rune_key)
            finally:
                screen.close()
        except (OSError, AttributeError) as e:
            _log('warning', f"ExileDeck rune_context scan failed: {e}")
            raw=''
        if serial!=self.serial or not ui_current(self, generation):
            return dict(waystone=False, stale=True)
        self.copied=raw
        if raw and is_waystone(raw):
            _log('info', f"ExileDeck F10 detected waystone ({len(raw)} chars)")
            return dict(waystone=True)
        _log('info', f"ExileDeck F10 not a waystone (copied={len(raw)} chars)")
        return dict(waystone=False, copied=bool(raw))

    async def waystone_marks(self,serial,lines,disabled=None,generation=None,geo=None):
        """Locate waystone mod rows (geometry-first, OCR fallback) and mark dangerous ones."""
        touch_activity()
        if serial!=self.serial or not ui_current(self, generation):
            return False
        raw=getattr(self,'copied',None) or ''
        if not is_waystone(raw):
            self.end_busy(generation)
            return False
        check=waystone_check(raw, disabled if isinstance(disabled, list) else [])
        located=None
        if isinstance(geo, dict) and isinstance(geo.get('boxes'), list) and len(geo['boxes']) == len(check['mods']):
            located=dict(tooltip=geo.get('tooltip'), boxes={i: b for i, b in enumerate(geo['boxes'])})
        if located is None:
            located=locate_mods(check['mods'], lines if isinstance(lines, list) else [])
        marks=[]
        missing=False
        for d in check['dangers']:
            box=located['boxes'].get(d['index'])
            if box:
                marks.append(dict(box=box, level=d['level'], text=clean_mod_line(d['line'])))
            else:
                missing=True
        fallback=None
        if not check['dangers']:
            fallback=dict(box=located.get('tooltip'), title='Waystone · '+(check['name'] or 'Safe'),
                          lines=[], empty='No dangerous mods', safe=True)
        elif missing or not marks:
            marks=[]
            fallback=dict(box=located.get('tooltip'), title='Waystone danger · '+(check['name'] or 'Waystone'),
                          lines=[dict(text=clean_mod_line(d['line']), level=d['level']) for d in check['dangers']])
        if self.panel is not None and not marks and not located.get('tooltip'):
            self.end_busy(generation)
            return True
        self.hide()
        try:
            from dqpanel import Panel
            self.panel=Panel()
            self.panel.draw_marks(marks, fallback)
            self.timer=asyncio.get_running_loop().call_later(WAYSTONE_MARK_SECONDS, self.hide)
        except (OSError, RuntimeError, ImportError, AttributeError, ValueError) as e:
            _log('warning', f"ExileDeck waystone overlay failed: {e}")
            self.hide()
            self.last=f'Waystone overlay failed: {type(e).__name__}'
            self.display([],'Waystone',f'Waystone overlay failed ({type(e).__name__}).',6)
        n=len(check['dangers'])
        self.last=f"Waystone check · {n} dangerous mod{'s' if n!=1 else ''}"
        self.end_busy(generation)
        return True

    async def hide_overlay(self):
        self.hide()

    async def set_overlay_open(self, opened):
        """Frontend reports whether the price-check modal is showing, so a hotkey can close it."""
        self.modal_open = opened is True
        return self.modal_open

    async def set_ui_busy(self, busy, generation=None):
        """Frontend reports a price check / Runeshape scan starting or finishing (loading state)."""
        if busy is True:
            if ui_current(self, generation):
                self.busy_generation=self.ui_generation
                self.busy_until=time.monotonic()+UI_BUSY_TIMEOUT
        else:
            self.end_busy(generation)
        return ui_busy(self)

    async def ui_is_current(self, generation=None):
        """Frontend asks whether results from generation may still be shown."""
        return ui_current(self, generation)

    async def show_quote(self,item,result,league,generation=None):
        if not ui_current(self, generation):
            return
        if not self.history:
            self.last=''
        card=dict(item=item,result=result,league=league)
        self.display([],item['name'],'',duration=13,card=card)
        self.end_busy(generation)

    async def show(self,title,message,generation=None):
        if not ui_current(self, generation):
            return
        self.history=[]
        self.last=str(title)[:50]+' · '+str(message)[:150]
        self.display([],str(title)[:50],str(message)[:150])
        self.end_busy(generation)

    async def rewards(self,serial,rows,league,generation=None):
        touch_activity()
        if serial!=self.serial or not ui_current(self, generation):
            return
        self.history=[]
        if not rows:
            self.last='No Runeshape list or Waystone found.'
            self.display([],f'{active_rune_hotkey} · Runeshape / Waystone',f'No Runeshape list or Waystone found. Hover a Waystone in inventory (not stash) and press {active_rune_hotkey}.',6)
            self.end_busy(generation)
            return
        async with lock:
            info=await asyncio.to_thread(league_info)
            if league not in info['leagues']:
                league=info['leagues'][0]
            result=await asyncio.to_thread(reward_prices,rows[:20],league)
        if serial!=self.serial or not ui_current(self, generation):
            return
        self.history=result['entries']
        self.last=league+' · '+(result['warning'] or 'Stack totals · gold = highest priced')
        self.display(self.history,'ExileDeck',self.last,15)
        self.end_busy(generation)

    async def set_hotkey(self,key):
        global active_hotkey
        # The price check, the Waystone / rune check and chat commands can never share a key.
        if isinstance(key,str) and key in HOTKEYS and key!=active_rune_hotkey and key not in active_chat_hotkeys.values():
            active_hotkey=key
        return active_hotkey

    async def set_rune_hotkey(self,key):
        global active_rune_hotkey
        if isinstance(key,str) and key in HOTKEYS and key!=active_hotkey and key not in active_chat_hotkeys.values():
            active_rune_hotkey=key
        return active_rune_hotkey

    async def set_chat_hotkeys(self,keys):
        """Replace all chat command keys; unknown commands and keys already in use are dropped."""
        global active_chat_hotkeys
        accepted={}
        for command in CHAT_COMMANDS:
            key=keys.get(command) if isinstance(keys,dict) else None
            if isinstance(key,str) and key in CHAT_HOTKEYS and key not in (active_hotkey,active_rune_hotkey,*accepted.values()):
                accepted[command]=key
        active_chat_hotkeys=accepted
        return dict(accepted)

    async def get_hotkeys(self):
        return dict(price=active_hotkey, rune=active_rune_hotkey)

    async def get_last_error(self):
        return dict(last_error_report) if last_error_report else {}

    async def copy_last_error(self):
        text = _format_error_report(last_error_report)
        if not text:
            return dict(ok=False, text='', path='')
        copied = False
        for cmd in (['xclip', '-selection', 'clipboard'], ['xsel', '--clipboard', '--input']):
            if shutil.which(cmd[0]):
                try:
                    env = dict(os.environ)
                    if getattr(self, 'display_name', None):
                        env['DISPLAY'] = self.display_name
                    subprocess.run(cmd, input=text.encode('utf-8'), env=env, timeout=2, check=False)
                    copied = True
                    break
                except Exception:
                    pass
        return dict(ok=True, copied=copied, text=text, path=last_error_report.get('log_path', ''))

    async def query(self,action,raw,league,selected):
        touch_activity()
        if not ICON_DATA and time.monotonic()-_last_icon_try>30:
            self.icons_task=asyncio.create_task(asyncio.to_thread(prefetch_common_icons))
        async with lock:
            return await asyncio.to_thread(run,action,raw,league,selected)

    async def _main(self):
        global _shutting_down
        _shutting_down=False
        self._stop=asyncio.Event()
        self.monitor=None
        self.icons_task=None
        load_cached_icons_from_disk()
        self.watcher=asyncio.create_task(watch(self))
        if not ICON_DATA:
            self.icons_task=asyncio.create_task(asyncio.to_thread(prefetch_common_icons))

    async def _unload(self):
        global _shutting_down
        _shutting_down=True
        stop=getattr(self,'_stop',None)
        if stop:
            stop.set()
        self.hide()
        self.enabled=False
        tasks=[]
        for name in ('watcher','monitor','icons_task'):
            task=getattr(self,name,None)
            if task and not task.done():
                task.cancel()
                tasks.append(task)
            setattr(self,name,None)
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks,return_exceptions=True),timeout=1.5)
            except asyncio.TimeoutError:
                pass


# --- Waystone danger check (F10 when the hovered item is a Waystone) ---
# Defaults start from Exiled Exchange 2's map-check defaults (reflect = deadly,
# maximum player resistances = warning) plus common dangerous PoE 2 waystone mods.
WAYSTONE_DANGERS = [
    ('reflect_phys', 'Monsters reflect #% of Physical Damage', 'deadly'),
    ('reflect_ele', 'Monsters reflect #% of Elemental Damage', 'deadly'),
    ('max_res', '#% maximum Player Resistances', 'warning'),
    ('no_damage', "Players and their Minions deal no damage for 3 out of every 10 seconds", 'deadly'),
    ('ele_weakness', 'Players are periodically Cursed with Elemental Weakness', 'warning'),
    ('temporal', 'Players are periodically Cursed with Temporal Chains', 'warning'),
    ('enfeeble', 'Players are periodically Cursed with Enfeeble', 'warning'),
    ('recovery', 'Players have #% less Recovery Rate of Life and Energy Shield', 'warning'),
    ('cooldown', 'Players have #% less Cooldown Recovery Rate', 'warning'),
    ('flasks', 'Players gain #% reduced Flask Charges', 'warning'),
    ('ignited', 'Area has patches of Ignited Ground', 'warning'),
    ('extra_chaos', 'Monsters deal #% of Damage as Extra Chaos', 'warning'),
    ('crit', 'Monsters have #% increased Critical Hit Chance', 'warning'),
    ('speed', 'Monsters have #% increased Attack, Cast and Movement Speed', 'warning'),
    ('penetration', 'Monster Damage Penetrates #% Elemental Resistances', 'warning'),
]


def _danger_key(text):
    text = ADV_RANGE.sub('', text)
    text = re.sub(r'\s*[-—–]\s*Unscalable Value\s*$', '', text)
    text = text.replace('—', ' ').replace('–', '-')
    text = re.sub(r'\((?:augmented|unscalable)\)', '', text)
    text = re.sub(r'\s*[-—]\s*Unscalable Value\s*$', '', text)
    text = re.sub(r'[-+]?\d+(?:\.\d+)?', '#', text)
    text = text.replace('#%', '#%').lower()
    key = re.sub(r'[^a-z#%]+', ' ', text).strip()
    return key.replace('periodically cursed', 'cursed')


def is_waystone(raw):
    if not isinstance(raw, str) or not valid(raw):
        return False
    lines = raw.replace('\r', '').splitlines()
    return lines[0].startswith('Item Class: Waystone') or any(
        re.match(r'^Waystone \(Tier \d+\)', l.strip()) for l in lines[:4])


def waystone_mods(raw):
    """Modifier lines of a copied waystone, in order, without headers and properties."""
    parts = re.split(r'\n-{5,}\n', raw.replace('\r', '').strip())
    mods = []
    for section in parts[1:]:
        lines = [l.strip() for l in section.splitlines() if l.strip()]
        if not lines or lines[0].startswith('Can be used in a Map Device'):
            continue
        if any(re.match(r'^(Monster Level|Item Level|Revives Available):', l) for l in lines):
            continue
        for line in lines:
            if line.startswith('{') or META_LINE.match(line) or line in ('Corrupted', 'Unidentified', 'Mirrored'):
                continue
            mods.append(line)
    return mods


def waystone_check(raw, disabled=()):
    """Dangerous mods on a waystone. disabled: ids of danger entries the user turned off."""
    disabled = set(disabled or ())
    rules = [(key, _danger_key(text), level, text) for key, text, level in WAYSTONE_DANGERS if key not in disabled]
    found = []
    mods = waystone_mods(raw)
    for index, line in enumerate(mods):
        key = _danger_key(line)
        for rid, rkey, level, text in rules:
            if key == rkey or (rkey.replace('#', '') and key.replace('#', '').strip() == rkey.replace('#', '').strip()):
                found.append(dict(index=index, line=line, id=rid, level=level, rule=text))
                break
    name = ''
    header = re.split(r'\n-{5,}\n', raw.replace('\r', '').strip())[0].splitlines()
    for l in header:
        if l.startswith('Rarity: '):
            rest = header[header.index(l) + 1:]
            name = rest[0] if rest else ''
            break
    return dict(name=name, mods=mods, dangers=found)
