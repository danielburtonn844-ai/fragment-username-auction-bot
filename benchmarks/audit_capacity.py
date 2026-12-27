"""Reproducible synthetic capacity check. No external requests or live data."""
import asyncio
import json
import resource
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from spb.db import DB
from spb.notify import Broadcaster
from spb.panels import q_auctions, q_ranks
from spb.pinyin import subset57
from spb.poster import render


def measure(call, repeats=20):
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        call()
        samples.append((time.perf_counter() - started) * 1000)
    return {'median_ms': round(sorted(samples)[len(samples)//2], 3), 'max_ms': round(max(samples), 3)}


async def main():
    with tempfile.TemporaryDirectory() as folder:
        db = DB(Path(folder) / 'capacity.db')
        names = subset57()
        ts = int(time.time())
        started = time.perf_counter()
        with db.transaction():
            db.conn.executemany(
                'INSERT INTO names(name,status,minbid,buy,end_at,is_word,py,zh,first_seen,last_seen,updated_at) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                ((name, 'On auction', 10 + i % 91, 0, '2027-01-01T00:00:00Z', int(i % 3 == 0), '', '', ts, ts, ts)
                 for i, name in enumerate(names)))
        output = {'synthetic_names': len(names), 'insert_seconds': round(time.perf_counter()-started, 3)}
        output['auction_page'] = measure(lambda: q_auctions(db))
        output['word_page'] = measure(lambda: q_auctions(db, word=True))
        output['ranks'] = measure(lambda: q_ranks(db))
        output['query_plans'] = {
            'word_rank': [r['detail'] for r in db.conn.execute("EXPLAIN QUERY PLAN SELECT * FROM names WHERE status='On auction' AND is_word=1 AND minbid BETWEEN 10 AND 100 ORDER BY minbid,name LIMIT 10")]
        }
        output['poster_cold'] = measure(lambda: render('beijing'), 1)
        output['poster_warm'] = measure(lambda: render('beijing'), 20)
        db.add_target('-1001', 'test', 'broadcast', 1)
        with db.transaction():
            db.conn.executemany(
                'INSERT INTO events(ts,name,etype,old_price,new_price,extra,fp,sent) VALUES(?,?,?,?,?,?,?,0)',
                ((ts, names[i % len(names)], 'new_auction', 0, 10, '{}', f'capacity-{i}') for i in range(10000)))
            db.conn.executemany(
                'INSERT INTO event_deliveries(event_id,chat_id,next_attempt) VALUES(?,?,?)',
                ((i, '-1001', ts + 3600) for i in range(1, 10001)))
        db.add_event('beijing', 'new_auction', 0, 11)
        db.commit()
        bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=123)))
        broadcaster = Broadcaster(SimpleNamespace(bot=bot), db)
        broadcaster._rate_wait = AsyncMock()
        started = time.perf_counter()
        with patch('spb.notify.poster.render', return_value=None):
            await broadcaster.deliver_pending()
        output['queue_10000_backoff_ms'] = round((time.perf_counter()-started)*1000, 3)
        output['fresh_event_delivered'] = bot.send_message.await_count == 1
        output['integrity'] = db.conn.execute('PRAGMA quick_check').fetchone()[0]
        output['max_rss_mib'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024, 2)
        db.close()
        print(json.dumps(output, ensure_ascii=False, indent=2))
        if not output['fresh_event_delivered'] or output['integrity'] != 'ok':
            raise SystemExit(1)


if __name__ == '__main__':
    asyncio.run(main())
