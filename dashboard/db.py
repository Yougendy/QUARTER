import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from .models import MarketContext
from .learning_store import LearningMixin


class Database(LearningMixin):
    def __init__(self, path: str):
        Path(path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS contexts (
                    asset TEXT PRIMARY KEY, payload TEXT NOT NULL, changed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS predictions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL, mode TEXT NOT NULL,
                    asset TEXT NOT NULL, market_ticker TEXT, window_key TEXT NOT NULL,
                    lead_seconds REAL NOT NULL, signal TEXT NOT NULL,
                    preference TEXT NOT NULL, evidence INTEGER NOT NULL,
                    model_version TEXT NOT NULL, price TEXT, target TEXT,
                    baseline_preference TEXT, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outcomes (
                    window_key TEXT PRIMARY KEY,
                    result TEXT NOT NULL CHECK(result IN ('yes','no')),
                    source TEXT NOT NULL CHECK(source IN ('official_kalshi','manual_observed')),
                    observed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ticks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT NOT NULL,
                    asset TEXT NOT NULL, event_ts REAL NOT NULL,
                    receipt_ts REAL NOT NULL, price TEXT NOT NULL,
                    size TEXT, provider TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ticks_mode_id ON ticks(mode,id);
                CREATE INDEX IF NOT EXISTS idx_pred_window ON predictions(window_key);
                CREATE TABLE IF NOT EXISTS scalp_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at REAL NOT NULL, asset TEXT NOT NULL, ticker TEXT,
                    status TEXT NOT NULL, direction TEXT NOT NULL, price REAL NOT NULL,
                    strength INTEGER NOT NULL, side TEXT, entry_ask REAL,
                    trigger_age REAL,
                    mark30_price REAL, mark30_at REAL, mark30_bid REAL,
                    mark60_price REAL, mark60_at REAL, mark60_bid REAL
                );
                CREATE INDEX IF NOT EXISTS idx_scalp_recent ON scalp_events(recorded_at);
            """)
            self.conn.commit()
            self.init_learning()

    def save_context(self, ctx: MarketContext):
        with self.lock, self.conn:
            self.conn.execute("INSERT INTO contexts(asset,payload,changed_at) VALUES(?,?,?) "
                              "ON CONFLICT(asset) DO UPDATE SET payload=excluded.payload, changed_at=excluded.changed_at",
                              (ctx.asset, ctx.model_dump_json(), datetime.now(timezone.utc).isoformat()))

    def delete_context(self, asset: str):
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM contexts WHERE asset=?", (asset,))

    def contexts(self) -> dict[str, MarketContext]:
        with self.lock:
            rows = self.conn.execute("SELECT asset,payload FROM contexts").fetchall()
            return {r["asset"]: MarketContext.model_validate_json(r["payload"]) for r in rows}

    def insert_prediction(self, event: dict):
        with self.lock, self.conn:
            self.conn.execute("""INSERT INTO predictions
                (created_at,mode,asset,market_ticker,window_key,lead_seconds,signal,preference,evidence,
                 model_version,price,target,baseline_preference,payload)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (event["timestamp"], event["mode"], event["asset"], event.get("market_ticker"),
                 event["window_key"], event["seconds_left"], event["action"], event["preference"],
                 event["strength"], event["model_version"], str(event.get("price")),
                 str(event.get("target")), event.get("baseline_preference"), json.dumps(event)))

    def list_predictions(self, limit=100) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("""SELECT p.id,p.payload,o.result,o.source AS outcome_source
                 FROM predictions p LEFT JOIN outcomes o ON p.window_key=o.window_key
                 ORDER BY p.id DESC LIMIT ?""", (min(1000,limit),)).fetchall()
        return [dict(json.loads(r["payload"]), id=r["id"], outcome=r["result"], outcome_source=r["outcome_source"]) for r in rows]

    def set_outcome(self, window_key: str, result: str, source: str):
        if source not in ("official_kalshi", "manual_observed") or result not in ("yes", "no"):
            raise ValueError("Invalid outcome")
        with self.lock, self.conn:
            previous = self.conn.execute("SELECT source FROM outcomes WHERE window_key=?", (window_key,)).fetchone()
            if previous and previous["source"] == "official_kalshi" and source != "official_kalshi":
                raise ValueError("Cannot replace an official result with a proxy")
            self.conn.execute("""INSERT INTO outcomes(window_key,result,source,observed_at)
                    VALUES(?,?,?,?) ON CONFLICT(window_key) DO UPDATE
                    SET result=excluded.result, source=excluded.source, observed_at=excluded.observed_at""",
                    (window_key, result, source, datetime.now(timezone.utc).isoformat()))

    def append_tick(self, mode, asset, event_ts, receipt_ts, price, size, provider):
        with self.lock, self.conn:
            self.conn.execute("INSERT INTO ticks(mode,asset,event_ts,receipt_ts,price,size,provider) VALUES(?,?,?,?,?,?,?)",
                              (mode,asset,event_ts,receipt_ts,str(price),str(size) if size else None,provider))

    def replay_ticks(self, limit=200000):
        with self.lock:
            rows = self.conn.execute("SELECT * FROM ticks WHERE mode='live' ORDER BY event_ts,id LIMIT ?",(limit,)).fetchall()
        return [dict(r) for r in rows]

    def pending_official(self, limit=20):
        with self.lock:
            rows=self.conn.execute("""SELECT DISTINCT p.market_ticker,p.window_key
                  FROM predictions p LEFT JOIN outcomes o ON p.window_key=o.window_key
                  WHERE p.mode='live' AND p.market_ticker IS NOT NULL AND o.window_key IS NULL
                  LIMIT ?""",(limit,)).fetchall()
        return [(r["market_ticker"],r["window_key"]) for r in rows]

    def evaluation(self):
        with self.lock:
            rows = self.conn.execute("""SELECT p.id,p.asset,p.window_key,p.lead_seconds,p.signal,p.preference,
                p.evidence,p.baseline_preference,o.result,o.source
                FROM predictions p LEFT JOIN outcomes o ON o.window_key=p.window_key
                WHERE p.mode='live' ORDER BY p.id""").fetchall()
        # One prediction per market window, asset, and lead-time bucket, selected nearest to the bucket.
        eligible = [dict(r) for r in rows if r["result"] is not None and r["source"] == "official_kalshi"]
        chosen: dict[tuple[Any, ...], dict] = {}
        for r in eligible:
            bucket = min((60,300,600), key=lambda x: abs(x-r["lead_seconds"]))
            if abs(bucket-r["lead_seconds"]) > (30 if bucket == 60 else 90):
                continue
            key = (r["asset"],r["window_key"],bucket)
            if key not in chosen or abs(r["lead_seconds"]-bucket) < abs(chosen[key]["lead_seconds"]-bucket):
                chosen[key] = dict(r, horizon=bucket)
        evaluated = list(chosen.values())
        called = [r for r in evaluated if r["preference"] in ("YES", "NO") and r["signal"] != "WAIT"]
        correct = sum(1 for r in called if r["preference"].lower() == r["result"])
        baseline = [r for r in evaluated if r["baseline_preference"] in ("YES", "NO")]
        base_correct = sum(1 for r in baseline if r["baseline_preference"].lower()==r["result"])
        def accuracy(items):
            return round(sum(1 for r in items if r["preference"].lower()==r["result"])/len(items),3) if items else None
        horizons={}
        for lead in (60,300,600):
            subset=[r for r in called if r["horizon"]==lead]
            horizons[str(lead)]={"n":len(subset),"accuracy":accuracy(subset)}
        buckets={}
        for low,high in ((0,25),(26,50),(51,75),(76,100)):
            subset=[r for r in called if low<=r["evidence"]<=high]
            buckets[f"{low}-{high}"]={"n":len(subset),"accuracy":accuracy(subset)}
        assets = {}
        for asset in ("BTC","ETH","SOL","XRP"):
            subset = [r for r in called if r["asset"] == asset]
            assets[asset] = {"n":len(subset),"accuracy": round(sum(1 for r in subset if r["preference"].lower()==r["result"])/len(subset),3) if subset else None}
        return {"total_predictions":len(rows),"official_evaluated_windows":len(set(r["window_key"] for r in evaluated)),
                "evaluated_lead_samples":len(evaluated),"directional_calls":len(called),
                "accuracy":round(correct/len(called),3) if called else None,
                "coverage":round(len(called)/len(evaluated),3) if evaluated else None,
                "baseline_accuracy":round(base_correct/len(baseline),3) if baseline else None,
                "wait_recordings":sum(1 for r in rows if r["signal"]=="WAIT"),
                "by_asset":assets,"by_horizon":horizons,"by_evidence_bucket":buckets,
                "wait_percentage":round(sum(1 for r in rows if r["signal"]=="WAIT")/len(rows),3) if rows else None,
                "sampling":"One nearest immutable snapshot per market and lead-time bucket (1m,5m,10m). Official results only."}

    def insert_scalp_event(self, item):
        """Log the call as issued. Never rewrite its original inputs."""
        with self.lock, self.conn:
            self.conn.execute("""INSERT INTO scalp_events
                (recorded_at,asset,ticker,status,direction,price,strength,side,entry_ask,trigger_age)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (item['recorded_at'],item['asset'],item.get('ticker'),item['status'],
                 item['direction'],item['price'],item['strength'],item.get('side'),
                 item.get('entry_ask'),item.get('trigger_age')))

    def mark_scalp_events(self, now, states, snapshot):
        """Forward-only 30/60-second marks. Missing timely samples remain null."""
        with self.lock, self.conn:
            rows=self.conn.execute("""SELECT * FROM scalp_events
                WHERE (mark30_at IS NULL OR mark60_at IS NULL)
                AND recorded_at >= ? ORDER BY id DESC LIMIT 400""",(now-7200,)).fetchall()
            for row in rows:
                s=states.get(row['asset'])
                if not s:continue
                q=snapshot.get('assets',{}).get(row['asset'],{}).get('scalp',{}).get('quote')
                for horizon in (30,60):
                    if row['mark%d_at'%horizon] is not None or now-row['recorded_at']<horizon:
                        continue
                    delay=now-row['recorded_at']-horizon
                    fresh=(s.status=='LIVE' and s.last_exchange_ts is not None and
                           s.last_exchange_ts>=row['recorded_at']+horizon and
                           s.last_receipt_ts is not None and now-s.last_receipt_ts<=8 and
                           now-s.last_exchange_ts<=8)
                    price=float(s.price) if fresh and delay<=10 and s.price is not None else None
                    if price is None and delay<=10:
                        continue
                    bid=None
                    if price is not None and q and q.get('ticker')==row['ticker'] and row['side']:
                        bid=q.get(row['side'].lower()+'_bid')
                    # Only known column names are interpolated (30, 60 from tuple).
                    sql=(f'UPDATE scalp_events SET mark{horizon}_at=?, mark{horizon}_price=?, '
                         f'mark{horizon}_bid=? WHERE id=?')
                    self.conn.execute(sql,(now,price,bid,row['id']))

    def scalp_history(self, limit=80):
        with self.lock:
            rows=self.conn.execute('SELECT * FROM scalp_events ORDER BY id DESC LIMIT ?',
                                   (min(500,max(1,limit)),)).fetchall()
        return [dict(r) for r in rows]

    def scalp_evaluation(self):
        with self.lock:
            rows=[dict(r) for r in self.conn.execute('SELECT * FROM scalp_events').fetchall()]
        def group(horizon):
            returns=[];marks=[]
            for r in rows:
                price=r['mark%d_price'%horizon]
                if price is None:continue
                sign=1 if r['direction']=='UP' else -1
                returns.append(sign*(price/r['price']-1)*100)
                bid=r['mark%d_bid'%horizon]
                if r['status']=='ENTRY CANDIDATE' and r['entry_ask'] is not None and bid is not None:
                    marks.append(bid-r['entry_ask'])
            return {'n':len(returns),
                    'followthrough_rate':round(sum(v>0 for v in returns)/len(returns),3) if returns else None,
                    'average_signed_return_pct':round(sum(returns)/len(returns),5) if returns else None,
                    'candidate_quote_samples':len(marks),
                    'gross_positive_best_bid_fraction':round(sum(v>0 for v in marks)/len(marks),3) if marks else None}
        return {'events':len(rows),'after_30s':group(30),'after_60s':group(60),
                'methodology':('Prospective Coinbase underlying 30s/60s direction only. '
                'Kalshi best-bid marks (if available) are NOT executable fills, nor profits after fees. '
                'Repeated shifts from the same asset/window are not independent. No historical backtest or calibrated odds.')}

    def close(self):
        with self.lock:
            self.conn.close()
