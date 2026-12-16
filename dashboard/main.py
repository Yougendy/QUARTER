"""Run: uvicorn dashboard.main:app --host 127.0.0.1 --port 8000"""
import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import time
import logging
import random
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .config import ASSETS, Settings
from .db import Database
from .engine import AnalysisEngine
from .feeds import AssetState, warm_start, coinbase_stream, demo_stream, replay_stream
from .markets import KalshiReader, QUARTER_HOUR_SERIES
from .models import MarketContext
from .learning import AdaptiveLearner, extract_features

logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(name)s %(message)s")
log=logging.getLogger(__name__)
ROOT=Path(__file__).resolve().parents[1]


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg=Settings()
    db=Database(cfg.database)
    states={a:AssetState(a) for a in ASSETS}
    engine=AnalysisEngine(cfg,db,states)
    learner=AdaptiveLearner(db,cfg)
    reader=KalshiReader()
    stop=asyncio.Event()
    changed=asyncio.Event()  # tick and quote event -> fast display push
    app.state.cfg=cfg
    app.state.db=db
    app.state.states=states
    app.state.engine=engine
    app.state.learner=learner
    app.state.reader=reader
    app.state.stop=stop
    app.state.changed=changed
    app.state.clients=set()
    app.state.latest=None

    def on_tick(asset):
        changed.set()
        s=states[asset]
        if cfg.mode=="live" and s.last_receipt_ts-s.last_sample_ts>=cfg.tick_sample_seconds:
            db.append_tick("live",asset,s.last_exchange_ts,s.last_receipt_ts,s.price_text,s.size,"Coinbase Exchange")
            s.last_sample_ts=s.last_receipt_ts

    async def source():
        if cfg.mode=="live":
            await warm_start(states)
            await coinbase_stream(states,stop,on_tick)
        elif cfg.mode=="demo":
            await demo_stream(states,stop,on_tick)
        else:
            await replay_stream(states,stop,on_tick,db,cfg.replay_speed)

    async def broadcast():
        """Two-speed delivery without changing the v1.4 signal decisions.

        Price-only WebSocket frames never run indicators, SQLite, or ML.
        Full evidence snapshots run on fresh ticks at most every 0.75s,
        or on a heartbeat during quiet feeds. One task owns all WS sends.
        """
        last_full=0.0
        last_push=0.0
        last_audit=0.0

        async def emit(payload):
            # A slow browser cannot stall exchange ingestion for everyone.
            for client in list(app.state.clients):
                try:
                    await asyncio.wait_for(client.send_json(payload), timeout=.35)
                except (WebSocketDisconnect, RuntimeError, asyncio.TimeoutError, OSError):
                    app.state.clients.discard(client)

        while not stop.is_set():
            try:
                await asyncio.wait_for(changed.wait(),timeout=cfg.fast_push_seconds)
            except asyncio.TimeoutError:
                pass
            changed.clear()
            gap=cfg.fast_push_seconds-(time.monotonic()-last_push)
            if gap>0:
                try:
                    await asyncio.wait_for(stop.wait(),timeout=gap)
                    break
                except asyncio.TimeoutError:
                    pass
            loop_now=time.monotonic()
            last_push=loop_now
            if loop_now-last_full<cfg.analysis_push_seconds:
                # Price labels can update without running the expensive engine.
                if app.state.clients:
                    current=time.time()
                    await emit({'type':'price_tick','timestamp':current,
                        'prices':{a:{'price':s.price,'data_age':round(max(0,current-(s.last_receipt_ts or 0)),2) if s.last_receipt_ts else None,
                            'status':s.status,'receipt_ts':s.last_receipt_ts} for a,s in states.items()}})
                continue
            last_full=loop_now
            data=engine.calculate()
            now=time.time()
            try:
                if cfg.mode=='live':
                    for asset in ASSETS:
                        vector=extract_features(asset,states,data,now,cfg.stale_seconds)
                        forecast=learner.predict(vector,now=now)
                        data['assets'][asset]['learned']=forecast
                        radar=data['assets'][asset]['scalp']
                        horizons=forecast.get('horizons',{})
                        # Preserve v1.4's entry gates; a held-out qualified ML
                        # disagreement can still veto, but cannot manufacture an entry.
                        checked=next(((h,horizons[str(h)]) for h in (15,30)
                            if horizons.get(str(h),{}).get('validated')),None)
                        if checked and radar['status']=='ENTRY CANDIDATE':
                            h,learned=checked
                            if learned['bias'] in ('UP','DOWN') and learned['bias']!=radar['bias']:
                                radar['status']='EARLY WATCH'
                                radar['blockers'].append(f'Validated learned {h}s price forecast conflicts; entry candidate vetoed')
                            elif learned['bias']==radar['bias']:
                                radar['reasons'].append(f'Held-out-qualified {h}s price forecast agrees (not Kalshi-profit proof)')
                else:
                    for asset in ASSETS:
                        data['assets'][asset]['learned']={'status':'DISABLED','bias':'WAIT','horizons':{},
                          'reason':'Learning and performance collection are disabled outside LIVE mode.'}
            except Exception as exc:
                log.exception('Learning inference failed: %s',exc)
                for asset in ASSETS:
                    data['assets'][asset].setdefault('learned',{'status':'UNAVAILABLE','bias':'WAIT',
                      'horizons':{},'reason':'Learning inference errored; v1.4 signals continue.'})
            engine.record(data)
            if cfg.mode=='live' and now-last_audit>=1.0:
                try:
                    learner.observe(states,data,now,quotes=engine.quotes)
                except Exception as exc:
                    log.exception('Learning observation failed: %s',exc)
            try:
                data['learning']=learner.summary()
            except Exception as exc:
                log.exception('Learning status failed: %s',exc)
                data['learning']={'model_status':'UNAVAILABLE','samples':0,
                  'note':'Learning summary error; original v1.4 scanner continues'}
            if cfg.mode=='live' and now-last_audit>=1.0:
                try:
                    db.mark_scalp_events(now,states,data)
                except Exception as exc:
                    log.exception('Scalp evaluation update failed: %s',exc)
                last_audit=now
            data['fast_path']={'push_interval_ms':round(1000*cfg.fast_push_seconds),
                               'analysis_interval_ms':round(1000*cfg.analysis_push_seconds),
                               'kalshi_poll_seconds':cfg.kalshi_quote_seconds,
                               'quote_channel':'REST (not streaming)',
                               'signal_rules':'v1.4 5s/15s (unchanged)'}
            app.state.latest=data
            await emit(data)

    async def sync_markets_once():
        """Auto-track public Kalshi *contract identities*, never invent strikes.

        Every asset has a known public 15m series. We query live market metadata
        when the current window is close to expiry or absent. Market tickers and
        cutoffs come from actual API responses. CF 60s opening average is NOT
        available from these public market responses; target_model.py builds a
        separately labeled Coinbase-only proxy for the research display.
        """
        now=time.time()
        candidates=[]
        wanted=[]
        for asset in ASSETS:
            old=engine.contexts.get(asset)
            if old and old.cutoff_at.timestamp()>now+35:
                engine.market_sync[asset]="AUTO-TRACKING " + (old.market_ticker or old.title)
                continue
            wanted.append(asset)
        if not wanted:
            return

        async def asset_candidates(asset):
            series=QUARTER_HOUR_SERIES[asset]
            previous=engine.contexts.get(asset)
            # If the user chose a different verified 15m series manually,
            # honor it on rollover rather than mixing contract families.
            if previous and previous.series_ticker and previous.series_ticker!=series:
                series=previous.series_ticker
            try:
                items=await reader.open_series_markets(series)
                return [{**m,"asset":asset,"series_ticker":series} for m in items]
            except (httpx.HTTPError,ValueError) as exc:
                log.info("Kalshi series %s unavailable: %s",series,exc)
                engine.market_sync[asset]="Kalshi series lookup unavailable; automatic target paused"
                return []

        groups=await asyncio.gather(*(asset_candidates(a) for a in wanted))
        for group in groups:
            candidates.extend(group)
        for asset in wanted:
            old=engine.contexts.get(asset)
            pool=[]
            for m in candidates:
                if m.get("asset")!=asset or m.get("status")!="open":
                    continue
                series=m.get("series_ticker")
                ticker=m.get("ticker") or ""
                if not ticker.startswith(str(series)+"-"):
                    continue
                try:
                    close=datetime.fromisoformat(str(m["close_time"]).replace("Z","+00:00"))
                    remaining=close.timestamp()-now
                    # Do not show a future window or an already expired one.
                    if not 0 < remaining <= 900:
                        continue
                except (KeyError,TypeError,ValueError):
                    continue
                pool.append((close,m))
            if not pool:
                engine.market_sync[asset]="No ACTIVE Kalshi 15m contract returned; will retry automatically"
                continue
            close,m=min(pool,key=lambda item:item[0])
            if old and old.market_ticker==m["ticker"] and old.cutoff_at.timestamp()>now:
                engine.market_sync[asset]="AUTO-TRACKING "+m["ticker"]
                continue
            # Some listing records omit detailed rules. Fetch the actual ticker;
            # an unrecognized contract is NOT silently mapped to a 15m average.
            if not m.get("rules_primary"):
                try:
                    m={**m,**(await reader.get_ticker(m["ticker"]))}
                except (httpx.HTTPError,ValueError) as exc:
                    engine.market_sync[asset]="Contract rule lookup unavailable; retrying"
                    continue
            method=m.get("settlement_method_hint")
            if method!="paired_averages" or not m.get("comparison_hint"):
                engine.market_sync[asset]="Unknown settlement rules; cannot auto-assign limit"
                continue
            rules='\n'.join(str(m.get(k) or '') for k in ("rules_primary","rules_secondary")).strip()
            context=MarketContext(
                asset=asset,title=str(m.get("title") or f"{asset} Kalshi 15m relative price"),
                target=None,
                start_at=close-timedelta(minutes=15),cutoff_at=close,trading_close_at=close,
                comparator=m["comparison_hint"],settlement_method="paired_averages",
                settlement_source=m.get("settlement_source_hint") or "CF Benchmarks (unverified index)",
                market_ticker=m["ticker"],series_ticker=m.get("series_ticker"),
                rules=rules,source="kalshi_auto",auto_follow=True,verified_rules=False,
                reference_feed_matches_chart=False)
            engine.set_context(context)
            changed.set()
            app.state.latest=None
            engine.market_sync[asset]=f"AUTO-TRACKING {m['ticker']} · Coinbase opening-minute target PROXY"

    async def auto_markets():
        while not stop.is_set():
            if cfg.mode=="live":
                try:
                    await sync_markets_once()
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    log.warning("Kalshi auto-sync unavailable: %s",exc)
                    for asset in ASSETS:
                        old=engine.contexts.get(asset)
                        if not old or old.cutoff_at.timestamp()<=time.time():
                            engine.market_sync[asset]="Kalshi unavailable; price outlook available, market calls WAIT"
            try:
                await asyncio.wait_for(stop.wait(),timeout=min(12.0, cfg.kalshi_refresh_seconds))
            except asyncio.TimeoutError:
                pass

    async def refresh_kalshi_quotes():
        # Public read-only Kalshi REST snapshots. Poll every 2s by default,
        # not every tick; respect 429 Retry-After and back off across assets.
        # Do not represent these REST values as streaming/executable quotes.
        backoff=0.0
        while not stop.is_set():
            too_many=False
            retry_after=0.0
            if cfg.mode == "live":
                now=time.time()
                async def fetch(asset, ticker):
                    try:
                        m=await reader.get_ticker(ticker)
                        if m.get('ticker')!=ticker or m.get('status')!='open':
                            return None
                        snap={**m,'received_at':time.time()}
                        # The ticker may have rolled over while REST was in flight.
                        current=engine.contexts.get(asset)
                        if not current or current.market_ticker!=ticker or current.cutoff_at.timestamp() <= time.time():
                            return None
                        engine.quotes[asset]=snap
                        engine.quote_history[asset].append(snap)
                        changed.set()
                        return None
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code==429:
                            try:
                                after=float(exc.response.headers.get('Retry-After','0'))
                            except (TypeError,ValueError):
                                after=0.0
                            log.warning('Kalshi REST rate limited; waiting before retry')
                            return ('throttled',after)
                        log.debug('Kalshi quote %s HTTP status %s',ticker,exc.response.status_code)
                    except (httpx.HTTPError,ValueError) as exc:
                        log.debug('Kalshi quote %s unavailable: %s',ticker,exc)
                    return None
                jobs=[]
                for asset,ctx in list(engine.contexts.items()):
                    if ctx.market_ticker and ctx.start_at.timestamp() <= now < ctx.cutoff_at.timestamp():
                        jobs.append(fetch(asset,ctx.market_ticker))
                if jobs:
                    outcomes=await asyncio.gather(*jobs)
                    for item in outcomes:
                        if item and item[0]=='throttled':
                            too_many=True
                            retry_after=max(retry_after,item[1])
                if too_many:
                    backoff=min(60,max(cfg.kalshi_quote_seconds,backoff*2 if backoff else 4))
                else:
                    backoff=0
            interval=max(cfg.kalshi_quote_seconds,backoff,retry_after)+random.random()*.16
            try:
                await asyncio.wait_for(stop.wait(),timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def resolve():
        while not stop.is_set():
            if cfg.mode=="live":
                for ticker,key in db.pending_official(limit=20):
                    try:
                        result=await reader.get_ticker(ticker)
                        if (result.get("status")=="settled" and result.get("result") in ("yes","no")
                                and not result.get("is_provisional")):
                            db.set_outcome(key,result["result"],"official_kalshi")
                    except (httpx.HTTPError,ValueError):
                        pass
            try:
                await asyncio.wait_for(stop.wait(),timeout=cfg.kalshi_refresh_seconds)
            except asyncio.TimeoutError:
                pass

    async def retrain_learning():
        # Immutable datasets and saved model versions survive process restarts.
        # Heavy fitting is isolated from the 1-second streaming loop.
        while not stop.is_set():
            if cfg.mode=='live':
                try:
                    await asyncio.to_thread(learner.train)
                except Exception as exc:
                    log.exception('Learning retrain failed: %s',exc)
            try:
                await asyncio.wait_for(stop.wait(),timeout=cfg.learn_retrain_seconds)
            except asyncio.TimeoutError:
                pass

    tasks=[asyncio.create_task(source()),asyncio.create_task(broadcast()),
           asyncio.create_task(retrain_learning()),
           asyncio.create_task(resolve()),asyncio.create_task(auto_markets()),
           asyncio.create_task(refresh_kalshi_quotes())]
    try:
        yield
    finally:
        stop.set()
        for t in tasks:
            t.cancel()
        for t in tasks:
            with suppress(asyncio.CancelledError):
                await t
        await reader.close()
        db.close()


app=FastAPI(title="Kalshi 15m Crypto Signal Research Dashboard",version="1.7.0",lifespan=lifespan)


@app.get("/")
async def index():
    return FileResponse(ROOT/"static"/"index.html")


@app.get("/style.css")
async def css():
    return FileResponse(ROOT/"static"/"style.css",media_type="text/css")


@app.get("/app.js")
async def js():
    return FileResponse(ROOT/"static"/"app.js",media_type="application/javascript")


@app.get("/health")
async def health():
    state=app.state.latest
    return {"ok":True,"mode":app.state.cfg.mode,"has_prices":bool(state and any(a["price"] is not None for a in state["assets"].values())),
            "assets":{a:s.status for a,s in app.state.states.items()}}


@app.get("/api/state")
async def state():
    # Never reuse a stale market/cutoff from the previous WebSocket frame.
    data=app.state.engine.calculate()
    data['learning']=app.state.learner.summary()
    now=time.time()
    if app.state.cfg.mode=='live':
        for asset in ASSETS:
            v=extract_features(asset,app.state.states,data,now,app.state.cfg.stale_seconds)
            data['assets'][asset]['learned']=app.state.learner.predict(v,now=now)
    else:
        for asset in ASSETS:
            data['assets'][asset]['learned']={'status':'DISABLED','bias':'WAIT','horizons':{},
                'reason':'Learning is disabled outside LIVE mode.'}
    data['fast_path']={'push_interval_ms':round(1000*app.state.cfg.fast_push_seconds),
                       'analysis_interval_ms':round(1000*app.state.cfg.analysis_push_seconds),
                       'signal_rules':'v1.4 5s/15s (unchanged)',
                       'kalshi_poll_seconds':app.state.cfg.kalshi_quote_seconds,
                       'quote_channel':'REST (not streaming)'}
    return data


@app.get("/api/candles/{asset}")
async def candles(asset:str,interval:int=Query(default=60)):
    asset=asset.upper()
    if asset not in ASSETS:
        raise HTTPException(404,"Unknown asset")
    if interval not in (60,300,900):
        raise HTTPException(422,"Only 1m, 5m or 15m")
    return {"asset":asset,"interval_seconds":interval,
            "candles":app.state.states[asset].recent_candles(interval),
            "notice":"History from Coinbase REST, unfinished candles from live locally aggregated ticker events. Volume is partial for live candles."}


@app.get("/api/markets")
async def contexts():
    return {a:c.model_json() for a,c in app.state.engine.contexts.items()}


@app.post("/api/market")
async def save_market(m:MarketContext):
    # Unknown settlement interpretation is allowed for display, never for a confident call.
    if app.state.cfg.mode != "demo" and m.source == "demo":
        raise HTTPException(422,"Only synthetic demo mode may use demo market contexts")
    app.state.engine.set_context(m)
    app.state.latest=None
    app.state.changed.set()
    app.state.engine.market_sync[m.asset]="Manually reviewed " + (m.market_ticker or m.title)
    return {"ok":True,"market":m.model_json()}


@app.delete("/api/market/{asset}")
async def delete_market(asset:str):
    asset=asset.upper()
    if asset not in ASSETS:
        raise HTTPException(404,"Unknown asset")
    app.state.engine.remove_context(asset)
    app.state.latest=None
    app.state.changed.set()
    return {"ok":True}


@app.get("/api/kalshi/lookup")
async def lookup(ticker:str=Query(min_length=2,max_length=120)):
    try:
        return await app.state.reader.get_ticker(ticker)
    except (ValueError,httpx.HTTPStatusError) as e:
        raise HTTPException(404,f"Cannot load Kalshi ticker: {str(e)[:150]}") from e
    except httpx.HTTPError as e:
        raise HTTPException(502,"Kalshi API unreachable") from e


@app.get("/api/kalshi/discover")
async def discover():
    try:
        return {"candidates":await app.state.reader.discover(),"warning":"Discovery is only a suggested candidate list. Inspect market-specific rules before using a target."}
    except (ValueError,httpx.HTTPError) as e:
        raise HTTPException(502,"Kalshi candidate discovery unavailable; use ticker lookup or manual configuration") from e


@app.get("/api/predictions")
async def predictions(limit:int=Query(100,ge=1,le=1000)):
    return {"predictions":app.state.db.list_predictions(limit)}


@app.get("/api/scalp/history")
async def scalp_history(limit:int=Query(80,ge=1,le=500)):
    return {"events":app.state.db.scalp_history(limit)}


@app.get("/api/scalp/evaluation")
async def scalp_evaluation():
    return app.state.db.scalp_evaluation()


@app.get('/api/learning/history')
async def learning_history(limit:int=Query(30,ge=1,le=200)):
    return {'observations':app.state.db.learning_history(limit)}


@app.get('/api/learning/stats')
async def learning_stats():
    return app.state.learner.summary()


@app.get('/api/evaluation')
async def evaluation():
    return app.state.db.evaluation()


class RuntimeSettings(BaseModel):
    min_evidence:int=Field(ge=0,le=100)
    min_seconds_left:int=Field(ge=0,le=300)
    stale_seconds:float=Field(gt=0,le=120)


@app.get("/api/settings")
async def get_settings():
    s=app.state.engine.settings
    return {"min_evidence":s.min_evidence,"min_seconds_left":s.min_seconds_left,
            "stale_seconds":s.stale_seconds,"mode":s.mode,"snapshot_seconds":s.snapshot_seconds}


@app.post("/api/settings")
async def change_settings(body:RuntimeSettings):
    app.state.engine.settings=replace(app.state.engine.settings, min_evidence=body.min_evidence,
                                       min_seconds_left=body.min_seconds_left,stale_seconds=body.stale_seconds)
    return await get_settings()


@app.websocket("/ws")
async def websocket(ws:WebSocket):
    await ws.accept()
    app.state.clients.add(ws)
    try:
        if app.state.latest:
            await ws.send_json(app.state.latest)
        while True:
            # We only accept pings, never instructions to execute trades.
            await ws.receive_text()
    except (WebSocketDisconnect,RuntimeError):
        pass
    finally:
        app.state.clients.discard(ws)
