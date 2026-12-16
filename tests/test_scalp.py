from datetime import datetime,timezone,timedelta

from dashboard.feeds import AssetState
from dashboard.markets import market_preview
from dashboard.models import MarketContext
from dashboard.scalp import tick_returns, evaluate_scalp, fresh_quote

NOW=10_000_000
UTC=timezone.utc


def state(asset='SOL',now=NOW,direction=1):
    s=AssetState(asset)
    for t in range(now-100,now+1):
        # flat prior to onset, growing directional movement near end
        dt=t-(now-15)
        p=100 if dt<=0 else 100+direction*(.005*dt + .0001*dt*dt)
        s.ingest(str(p),t,t)
    return s


def market(now=NOW):
    return MarketContext(asset='SOL',title='SOL relative move',target=None,
        start_at=datetime.fromtimestamp(now-400,UTC),
        cutoff_at=datetime.fromtimestamp(now+300,UTC),
        market_ticker='KXSOL15M-TEST',settlement_method='paired_averages',
        settlement_source='CF Benchmarks SOLUSDRTI',comparator='gte',
        rules='Two 60-second CF Benchmarks averages, opening and closing',
        verified_rules=False)


def quote(now=NOW):
    return dict(ticker='KXSOL15M-TEST',status='open',received_at=now-2,
      yes_bid_dollars='0.3900',yes_ask_dollars='0.4100',
      no_bid_dollars='0.5900',no_ask_dollars='0.6100',
      yes_ask_size_fp='60',yes_bid_size_fp='60',no_ask_size_fp='30',no_bid_size_fp='70')


def evaluate(s=None,q=None,ctx=None,now=NOW,onsets=None):
    s=s if s is not None else state()
    return evaluate_scalp('SOL',s,{'volatility_1m':.001},
        {'SOL':s},market(now) if ctx is None else ctx,
        quote(now) if q is None else q,now,8,onsets if onsets is not None else {})


def test_micro_features_honor_past_ticks_and_change_fast():
    s=state()
    x=tick_returns(s.ticks,s.price,NOW)
    assert x[5]>0 and x[15]>x[5] and x[30]>0
    assert x[60]>0
    assert tick_returns([(NOW-3,100),(NOW,100.1)],100.1,NOW)[15] is None


def test_kalshi_public_market_ends_have_real_bid_ask_fields():
    m=market_preview({'ticker':'KXSOL15M-TEST','yes_bid_dollars':'0.2500',
          'no_bid_dollars':'0.7300','yes_ask_dollars':'0.2700','no_ask_dollars':'0.7500'})
    assert m['yes_bid_dollars']=='0.2500'
    assert m['no_bid_dollars']=='0.7300'


def test_early_candidate_uses_bid_and_ask_and_is_not_a_settlement_probability():
    x=evaluate()
    assert x['status']=='ENTRY CANDIDATE',x
    assert x['early'] and x['bias']=='UP' and x['side']=='YES'
    assert x['buy_ask']==.41 and x['sell_bid']==.39
    assert abs(x['spread_cents']-2)<1e-7
    assert x['trigger_age_seconds']==0
    assert 'no calibrated' in x['note']


def test_no_false_entry_when_quote_stale_wrong_ticker_or_wide():
    s=state()
    old=quote();old['received_at']=NOW-25
    assert evaluate(s,q=old)['status']=='EARLY WATCH'
    wrong=quote();wrong['ticker']='OTHER'
    assert evaluate(s,q=wrong)['status']=='EARLY WATCH'
    wide=quote();wide['yes_bid_dollars']='0.2900'
    result=evaluate(s,q=wide)
    assert result['status']=='EARLY WATCH' and 'spread' in ' '.join(result['blockers'])


def test_expired_contract_and_feed_outage_disable_entries():
    s=state()
    old=market()
    old.cutoff_at=datetime.fromtimestamp(NOW-1,UTC)
    assert evaluate(s,ctx=old)['status']=='EARLY WATCH'
    s.status='RECONNECTING'
    assert evaluate(s)['status']=='DATA UNAVAILABLE'


def test_new_shift_becomes_chase_risk_after_25s():
    s=state()
    onset={'SOL':(1,NOW-35)}
    x=evaluate(s,onsets=onset)
    assert x['status']=='MOVE UNDERWAY'
    assert not x['early']


def test_less_than_market_maps_up_move_to_no_and_uses_no_bid():
    s=state()
    ctx=market()
    ctx.comparator='lt'
    x=evaluate(s,ctx=ctx)
    assert x['status']=='ENTRY CANDIDATE'
    assert x['side']=='NO' and x['buy_ask']==.61 and x['sell_bid']==.59


def test_empty_bid_does_not_support_entry():
    q=quote();q['yes_bid_dollars']=None
    x=evaluate(q=q)
    assert x['status']=='EARLY WATCH'
    assert 'bid/ask' in ' '.join(x['blockers'])


def test_audit_records_only_forward_observations(tmp_path):
    from dashboard.db import Database
    db=Database(str(tmp_path/'audit.sqlite'))
    db.insert_scalp_event({'recorded_at':NOW-40,'asset':'SOL','ticker':'KXSOL15M-TEST',
                           'status':'ENTRY CANDIDATE','direction':'UP','price':100.0,
                           'strength':55,'side':'YES','entry_ask':.41,'trigger_age':1})
    s=state(now=NOW)
    snapshot={'assets':{'SOL':{'scalp':{'quote':{'ticker':'KXSOL15M-TEST','yes_bid':.45}}}}}
    db.mark_scalp_events(NOW,{'SOL':s},snapshot)
    one=db.scalp_history()[0]
    assert one['mark30_price'] is not None and one['mark60_price'] is None
    assert one['mark30_bid']==.45
    s.ingest('102',NOW+21,NOW+21)
    db.mark_scalp_events(NOW+21,{'SOL':s},snapshot)
    full=db.scalp_history()[0]
    assert full['mark60_price']==102
    report=db.scalp_evaluation()
    assert report['after_30s']['n']==1 and report['after_60s']['n']==1
    assert report['after_60s']['gross_positive_best_bid_fraction']==1.0
    assert report['after_60s']['followthrough_rate']==1.0
    db.close()


def test_forward_audit_marks_missing_when_no_fresh_tick(tmp_path):
    from dashboard.db import Database
    db=Database(str(tmp_path/'audit.sqlite'))
    db.insert_scalp_event({'recorded_at':NOW-60,'asset':'SOL','ticker':None,
                           'status':'EARLY WATCH','direction':'DOWN','price':100.0,
                           'strength':40,'side':None,'entry_ask':None,'trigger_age':0})
    s=AssetState('SOL')
    db.mark_scalp_events(NOW,{'SOL':s},{'assets':{'SOL':{'scalp':{'quote':None}}}})
    x=db.scalp_history()[0]
    assert x['mark30_price'] is None and x['mark60_price'] is None
    assert x['mark30_at'] is not None  # Missing, not a fabricated future outcome.
    db.close()
