"""SQLite research storage. Append-only original snapshots, labels and model versions."""
import json
import math
import time

HORIZONS=(15,30,60)


class LearningMixin:
    def init_learning(self):
        with self.lock, self.conn:
            self.conn.executescript('''
            CREATE TABLE IF NOT EXISTS learning_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                asset TEXT NOT NULL, origin_ts REAL NOT NULL, recorded_at REAL NOT NULL,
                window_id INTEGER NOT NULL, origin_price REAL NOT NULL,
                features_json TEXT NOT NULL, ticker TEXT,
                UNIQUE(asset, origin_ts)
            );
            CREATE INDEX IF NOT EXISTS idx_learning_samples_time ON learning_samples(origin_ts);
            CREATE TABLE IF NOT EXISTS learning_labels (
                sample_id INTEGER NOT NULL, horizon INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('OBSERVED','FLAT','MISSING')),
                end_ts REAL, end_price REAL, signed_return REAL, direction INTEGER,
                labeled_at REAL NOT NULL,
                PRIMARY KEY(sample_id,horizon),
                FOREIGN KEY(sample_id) REFERENCES learning_samples(id)
            );
            CREATE TABLE IF NOT EXISTS learning_models (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL, version TEXT NOT NULL,
                status TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS learning_forecasts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sample_id INTEGER NOT NULL, model_id INTEGER NOT NULL,
                horizon INTEGER NOT NULL, bias TEXT NOT NULL,
                model_score REAL NOT NULL, status TEXT NOT NULL,
                UNIQUE(sample_id,horizon),
                FOREIGN KEY(sample_id) REFERENCES learning_samples(id)
            );
            CREATE INDEX IF NOT EXISTS idx_learning_label_horizon ON learning_labels(horizon,sample_id);
            CREATE TABLE IF NOT EXISTS learning_entry_quotes (
                sample_id INTEGER PRIMARY KEY, asset TEXT NOT NULL,
                ticker TEXT NOT NULL, comparator TEXT NOT NULL,
                quote_received_at REAL NOT NULL,
                yes_ask REAL, no_ask REAL, yes_bid REAL, no_bid REAL,
                yes_ask_size REAL, no_ask_size REAL
            );
            CREATE TABLE IF NOT EXISTS learning_quote_marks (
                sample_id INTEGER NOT NULL, horizon INTEGER NOT NULL,
                side TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('OBSERVED','MISSING')),
                quote_received_at REAL, sell_bid REAL, bid_size REAL,
                gross_edge_per_contract REAL, assessed_at REAL NOT NULL,
                PRIMARY KEY(sample_id,horizon,side)
            );
            ''')

    def learning_recent_samples(self):
        with self.lock:
            rows=self.conn.execute('SELECT asset,MAX(origin_ts) AS t FROM learning_samples GROUP BY asset').fetchall()
        return {r['asset']:r['t'] for r in rows}

    def learning_insert_sample(self,asset,origin_ts,recorded_at,price,features,ticker=None):
        if price is None or not math.isfinite(float(price)) or float(price)<=0:
            return None
        with self.lock,self.conn:
            cur=self.conn.execute('''INSERT OR IGNORE INTO learning_samples
                (asset,origin_ts,recorded_at,window_id,origin_price,features_json,ticker)
                VALUES(?,?,?,?,?,?,?)''',(asset,origin_ts,recorded_at,int(origin_ts//900),
                    float(price),json.dumps(features,separators=(',',':')),ticker))
            return cur.lastrowid if cur.rowcount else None

    def learning_insert_forecasts(self,sample_id,prediction):
        with self.lock,self.conn:
            for h,x in prediction.get('horizons',{}).items():
                self.conn.execute('''INSERT OR IGNORE INTO learning_forecasts
                    (sample_id,model_id,horizon,bias,model_score,status) VALUES(?,?,?,?,?,?)''',
                    (sample_id,prediction['model_id'],int(h),x['bias'],x['model_score'],prediction['status']))

    def learning_resolve_samples(self,states,now):
        """Only first *future* exchange tick in [observation+h, observation+h+8] labels a sample.

        Late ticks or missing feed leave an explicit MISSING label, not an interpolated
        or fabricated price. Original features are immutable.
        """
        result={'observed':0,'flat':0,'missing':0}
        with self.lock,self.conn:
            for h in HORIZONS:
                rows=self.conn.execute('''SELECT o.* FROM learning_samples o
                    LEFT JOIN learning_labels l ON l.sample_id=o.id AND l.horizon=?
                    WHERE l.sample_id IS NULL AND o.origin_ts<=? ORDER BY o.id LIMIT 400''',
                    (h,now-h)).fetchall()
                for row in rows:
                    state=states.get(row['asset'])
                    due=row['origin_ts']+h
                    observation=None
                    if state is not None:
                        observation=next(((ts,p) for ts,p,*_ in state.ticks
                                          if due<=ts<=due+8 and ts<=now),None)
                    if observation is None and now<due+8:
                        continue
                    status='MISSING';price=None;end_ts=None;delta=None;direction=None
                    if observation is not None:
                        end_ts,price=observation
                        delta=math.log(price/row['origin_price'])
                        # Flat/very tiny movements are not secretly labeled as wins.
                        direction=1 if delta>0.00005 else 0 if delta < -0.00005 else None
                        status='OBSERVED' if direction is not None else 'FLAT'
                    self.conn.execute('''INSERT OR IGNORE INTO learning_labels
                        (sample_id,horizon,status,end_ts,end_price,signed_return,direction,labeled_at)
                        VALUES(?,?,?,?,?,?,?,?)''',(row['id'],h,status,end_ts,price,delta,direction,now))
                    result[status.lower()]+=1
        return result

    def learning_training_data(self):
        with self.lock:
            rows=self.conn.execute('''SELECT o.id AS sample_id,o.asset,o.origin_ts,o.window_id,
                o.features_json,l.horizon,l.direction AS label
                FROM learning_samples o JOIN learning_labels l ON l.sample_id=o.id
                WHERE l.status='OBSERVED' AND l.direction IN (0,1)
                ORDER BY o.origin_ts DESC LIMIT 180000''').fetchall()
        return [{**dict(r),'features':json.loads(r['features_json'])} for r in rows]

    def learning_save_model(self,result):
        now=time.time()
        with self.lock,self.conn:
            cur=self.conn.execute('''INSERT INTO learning_models(created_at,version,status,payload)
                VALUES(?,?,?,?)''',(now,result['version'],result['status'],
                    json.dumps(result,separators=(',',':'))))
            return cur.lastrowid

    def learning_latest_model(self):
        with self.lock:
            row=self.conn.execute('SELECT * FROM learning_models ORDER BY id DESC LIMIT 1').fetchone()
        return dict(json.loads(row['payload']),id=row['id'],created_at=row['created_at']) if row else None

    def learning_stats(self):
        with self.lock:
            counts=self.conn.execute('''SELECT COUNT(*) AS n,COUNT(DISTINCT window_id) AS windows,
                MIN(origin_ts) AS first_ts,MAX(origin_ts) AS last_ts
                FROM learning_samples''').fetchone()
            stats=self.conn.execute('''SELECT status,COUNT(*) AS n FROM learning_labels GROUP BY status''').fetchall()
        return {'samples':counts['n'],'distinct_windows':counts['windows'],
                'first_sample_at':counts['first_ts'],'last_sample_at':counts['last_ts'],
                'labels':{x['status']:x['n'] for x in stats}}

    def learning_forward_results(self):
        with self.lock:
            rows=self.conn.execute('''SELECT o.asset,o.window_id,f.horizon,f.bias,
                f.model_score,f.status AS model_status,l.direction AS label
                FROM learning_forecasts f
                JOIN learning_samples o ON o.id=f.sample_id
                JOIN learning_labels l ON l.sample_id=f.sample_id AND l.horizon=f.horizon
                WHERE l.status='OBSERVED' ORDER BY o.origin_ts ASC''').fetchall()
        # Reduce serial dependence: use only first labeled sample in each
        # (asset, 15m UTC window, horizon). No retrospective signal selection.
        chosen={}
        for r in rows:
            key=(r['asset'],r['window_id'],r['horizon'])
            chosen.setdefault(key,dict(r))
        result={}
        for h in HORIZONS:
            relevant=[r for r in chosen.values() if r['horizon']==h and r['bias']!='WAIT']
            hits=sum((r['bias']=='UP')==bool(r['label']) for r in relevant)
            brier=sum((r['model_score']/100-r['label'])**2 for r in relevant)
            result[str(h)]={'n':len(relevant),
                            'direction_accuracy':round(hits/len(relevant),4) if relevant else None,
                            'brier_uncalibrated':round(brier/len(relevant),5) if relevant else None,
                            'unit':'one first labeled forecast per asset × 15-minute UTC time block'}
        return result

    def learning_insert_quote(self,sample_id,asset,ticker,comparator,quote,now):
        """Snapshot a *public* Kalshi quote only when matched, open and fresh."""
        if (not quote or not ticker or quote.get('ticker')!=ticker or
                quote.get('status')!='open'):
            return False
        at=quote.get('received_at')
        if at is None or not (0<=now-at<=9):return False
        def val(key):
            try:
                v=float(quote.get(key))
                return v if math.isfinite(v) and 0<v<1 else None
            except (TypeError,ValueError):return None
        yesask=val('yes_ask_dollars');noask=val('no_ask_dollars')
        if yesask is None and noask is None:return False
        def size(key):
            try:
                v=float(quote.get(key))
                return v if math.isfinite(v) and v>=0 else None
            except (TypeError,ValueError):return None
        with self.lock,self.conn:
            self.conn.execute('''INSERT OR IGNORE INTO learning_entry_quotes
                (sample_id,asset,ticker,comparator,quote_received_at,yes_ask,no_ask,
                 yes_bid,no_bid,yes_ask_size,no_ask_size)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                (sample_id,asset,ticker,comparator,at,yesask,noask,
                 val('yes_bid_dollars'),val('no_bid_dollars'),
                 size('yes_ask_size_fp'),size('no_ask_size_fp')))
        return True

    def learning_resolve_quote_marks(self,quotes,now):
        """Only later *fresh* quotes for the SAME ticker are usable.

        Best bid less prior ask is indicative gross price change, NOT a fill.
        """
        found=0
        with self.lock,self.conn:
            for h in HORIZONS:
                for side in ('YES','NO'):
                    rows=self.conn.execute('''SELECT q.*,o.origin_ts FROM learning_entry_quotes q
                        JOIN learning_samples o ON o.id=q.sample_id
                        LEFT JOIN learning_quote_marks m ON m.sample_id=q.sample_id
                            AND m.horizon=? AND m.side=?
                        WHERE m.sample_id IS NULL AND o.origin_ts<=?
                        ORDER BY o.id LIMIT 400''',(h,side,now-h)).fetchall()
                    for r in rows:
                        due=r['origin_ts']+h
                        quote=quotes.get(r['asset']) if quotes else None
                        received=quote.get('received_at') if quote else None
                        valid=bool(quote and quote.get('ticker')==r['ticker']
                                   and quote.get('status')=='open' and received is not None
                                   and due<=received<=due+8 and 0<=now-received<=9)
                        if not valid and now<due+8:continue
                        price=None;size=None;edge=None
                        entry=r['yes_ask' if side=='YES' else 'no_ask']
                        if valid and entry is not None:
                            try:
                                price=float(quote.get(side.lower()+'_bid_dollars'))
                                size=float(quote.get(side.lower()+'_bid_size_fp'))
                                if not(0<price<1 and math.isfinite(size) and size>=1):
                                    valid=False
                            except (TypeError,ValueError):valid=False
                        else:valid=False
                        if valid:edge=round(price-entry,7)
                        self.conn.execute('''INSERT OR IGNORE INTO learning_quote_marks
                            (sample_id,horizon,side,status,quote_received_at,sell_bid,
                             bid_size,gross_edge_per_contract,assessed_at)
                            VALUES(?,?,?,?,?,?,?,?,?)''',
                            (r['sample_id'],h,side,'OBSERVED' if valid else 'MISSING',
                             received if valid else None,price if valid else None,
                             size if valid else None,edge,now))
                        found+=1
        return found

    def learning_quote_forward_results(self):
        """Prospective model-side marks against latest Kalshi top bids, if present."""
        with self.lock:
            rows=self.conn.execute('''SELECT o.asset,o.window_id,f.horizon,f.bias,
                e.comparator,m.gross_edge_per_contract
                FROM learning_forecasts f
                JOIN learning_samples o ON o.id=f.sample_id
                JOIN learning_entry_quotes e ON e.sample_id=o.id
                JOIN learning_quote_marks m ON m.sample_id=o.id AND m.horizon=f.horizon
                AND m.side=(CASE WHEN (f.bias='UP' AND e.comparator IN ('gt','gte'))
                      OR (f.bias='DOWN' AND e.comparator IN ('lt','lte'))
                      THEN 'YES' ELSE 'NO' END)
                WHERE f.bias IN ('UP','DOWN') AND m.status='OBSERVED'
                ORDER BY o.origin_ts''').fetchall()
        chosen={}
        for r in rows:
            chosen.setdefault((r['asset'],r['window_id'],r['horizon']),dict(r))
        result={}
        for h in HORIZONS:
            relevant=[r for r in chosen.values() if r['horizon']==h]
            gains=[r['gross_edge_per_contract']*100 for r in relevant
                   if r['gross_edge_per_contract'] is not None]
            result[str(h)]={'n':len(gains),
                'gross_bid_above_entry_ask_fraction':round(sum(v>0 for v in gains)/len(gains),4) if gains else None,
                'average_indicative_gross_cents':round(sum(gains)/len(gains),2) if gains else None}
        return result

    def learning_history(self, limit=30):
        """Inspectable immutable research observations, with separately arrived labels."""
        with self.lock:
            rows=self.conn.execute('''SELECT o.*,q.yes_ask,q.no_ask,
                 (SELECT status FROM learning_labels WHERE sample_id=o.id AND horizon=15) AS h15,
                 (SELECT status FROM learning_labels WHERE sample_id=o.id AND horizon=30) AS h30,
                 (SELECT status FROM learning_labels WHERE sample_id=o.id AND horizon=60) AS h60
                 FROM learning_samples o LEFT JOIN learning_entry_quotes q ON q.sample_id=o.id
                 ORDER BY o.id DESC LIMIT ?''',(max(1,min(200,limit)),)).fetchall()
        return [{'id':r['id'],'asset':r['asset'],'observed_at':r['origin_ts'],
                 'price':r['origin_price'],'ticker':r['ticker'],
                 'features':json.loads(r['features_json']),
                 'labels':{'15':r['h15'] or 'PENDING','30':r['h30'] or 'PENDING',
                           '60':r['h60'] or 'PENDING'},
                 'yes_ask':r['yes_ask'],'no_ask':r['no_ask']} for r in rows]
