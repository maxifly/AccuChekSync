import json
import re
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path
from datetime import datetime
import yaml

ROOT = Path(__file__).resolve().parent

def main():
    cfg = yaml.safe_load((ROOT / 'config.yaml').read_text(encoding='utf-8'))
    library = (ROOT / cfg['library_path']).resolve()
    if not (library / 'src' / 'cli.py').is_file():
        raise ValueError(f'Library not found: {library}')
    url = cfg['victoriametrics_url'].rstrip('/')
    if 'IP_HOME_ASSISTANT' in url:
        raise ValueError('Set victoriametrics_url in config.yaml first')
    metric = cfg.get('metric_name', 'blood_glucose_mmol_l')
    if not isinstance(metric, str) or not re.fullmatch(r'[a-zA-Z_:][a-zA-Z0-9_:]*', metric):
        raise ValueError('Invalid metric_name in config.yaml')
    destination = json.dumps([url, metric], separators=(',', ':'))
    backups = ROOT / 'backups'
    backups.mkdir(exist_ok=True)
    dump = backups / (datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.json')
    subprocess.run([sys.executable, '-m', 'src.cli', 'dump', '--out', str(dump), '--include-device'], cwd=library, check=True)
    data = json.loads(dump.read_text(encoding='utf-8'))
    records = data['records']
    if data['count'] != len(records):
        raise ValueError('Record count mismatch')
    serial = str(data.get('device', {}).get('serial') or 'active')
    labels = {'__name__': metric, 'device': 'accuchek_active', 'meter': serial}
    with sqlite3.connect(ROOT / 'sync.sqlite3') as db:
        db.execute('CREATE TABLE IF NOT EXISTS imported (destination TEXT, meter TEXT, ts INTEGER, value REAL, PRIMARY KEY(destination,meter,ts,value))')
        # Migrate previous default-metric bookkeeping without reimporting.
        if metric == 'blood_glucose_mmol_l':
            db.execute('INSERT OR IGNORE INTO imported SELECT ?, meter, ts, value FROM imported WHERE destination=?', (destination, url))
        pending = {}
        for r in records:
            # Interpret meter wall-clock time in the Windows local timezone.
            dt = datetime.fromisoformat(r['timestamp'])
            ts = int(dt.timestamp() * 1000)
            value = float(r['mmol/L'])
            if not (0 < value < 100):
                raise ValueError('Unexpected glucose value; inspect JSON before importing')
            key = (destination, serial, ts, value)
            if not db.execute('SELECT 1 FROM imported WHERE destination=? AND meter=? AND ts=? AND value=?', key).fetchone():
                pending[key] = (ts, value)
        print(f'Received: {len(records)}; new unique records: {len(pending)}')
        if not pending:
            return
        pairs = sorted(pending.values())
        if len({t for t,v in pairs}) != len(pairs):
            raise ValueError('Different readings share a timestamp; inspect JSON before importing')
        payload = json.dumps({'metric': labels, 'timestamps': [t for t,v in pairs], 'values': [v for t,v in pairs]}, allow_nan=False).encode() + b'\n'
        req = urllib.request.Request(url + '/api/v1/import', data=payload, headers={'Content-Type':'application/json'}, method='POST')
        with urllib.request.urlopen(req, timeout=30) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(f'HTTP {response.status}')
        db.executemany('INSERT OR IGNORE INTO imported VALUES (?,?,?,?)', pending.keys())
        print(f'HTTP accepted: {len(pending)} records. Verify in VictoriaMetrics/Grafana.')

if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(1)
