"""Export desktop execution evidence, optionally backfill archive observations without changing trading state."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import sqlite3
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from monitor.jd_execution_journal import append, ensure, ORDER_FIELDS


def backfill(conn, bank, since):
    ensure(conn)
    rows = conn.execute("SELECT t.payload,a.started_at FROM ai_analysis_archives a JOIN ai_analysis_artifacts t ON t.archive_id=a.id WHERE t.kind='input_context' AND julianday(a.started_at)>=julianday(?) ORDER BY a.id,t.id",(since,)).fetchall()
    for raw, at in rows:
        context = json.loads(gzip.decompress(raw))
        source = ((context.get('live_readonly_accounts') or {}).get('accounts') or {}).get(bank) or {}
        part = source.get('pending_orders') or {}
        seen = (source.get('component_times') or {}).get('pending_orders')
        # Older model inputs omitted source; retain archived observations without claiming desktop provenance.
        if not part.get('complete') or part.get('status') != 'fresh' or not seen: continue
        records = [{k:o[k] for k in ORDER_FIELDS if k in o} for o in part.get('records',[])]
        append(conn,bank,'historical_pending_snapshot',{'at':seen,'records':records,'complete':True,'source':'archived_input_context'},seen)


def report(conn, bank, since):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='jd_execution_journal'").fetchone():
        return {'bank':bank,'events':[],'note':'执行流水尚未初始化；缺失记录不能推定为无交易。'}
    events = [{'id':r[0],'kind':r[1],'observed_at':r[2],'request_id':r[3],'advice_id':r[4],'data':json.loads(r[5])}
              for r in conn.execute('SELECT id,kind,observed_at,request_id,advice_id,payload FROM jd_execution_journal WHERE bank=? AND julianday(observed_at)>=julianday(?) ORDER BY julianday(observed_at),id',(bank,since))]
    return {'bank':bank,'events':events,'note':'待成交消失不等于成交或撤成；成交价格、手续费未显示时保留未知，不能以余额或持仓差额补造。'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',type=Path,required=True)
    parser.add_argument('--bank',choices=['zheshang','minsheng'],default='zheshang')
    parser.add_argument('--since',default='1970-01-01T00:00:00+00:00')
    parser.add_argument('--backfill',action='store_true',help='Append historical observations only; does not change advice, pending orders or controls')
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    parsed = datetime.fromisoformat(args.since)
    if parsed.tzinfo is None: parser.error('--since requires a timezone')
    since = parsed.astimezone(timezone.utc).isoformat()
    uri = args.db.resolve().as_uri() + ('?mode=rw' if args.backfill else '?mode=ro')
    with closing(sqlite3.connect(uri,uri=True,timeout=10)) as conn:
        if args.backfill:
            with conn: backfill(conn,args.bank,since)
        output = json.dumps(report(conn,args.bank,since),ensure_ascii=False,indent=2)
    if args.output:
        with args.output.open('x',encoding='utf-8') as handle: handle.write(output)
    else: print(output)


if __name__ == '__main__': main()
