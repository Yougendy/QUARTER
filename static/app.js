/* QUARTER browser client. No API calls modify an exchange account or submit an order. */
'use strict';
const ASSETS=['BTC','ETH','SOL','XRP'];
const $=id=>document.getElementById(id);
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money=(v,a='BTC')=>v===null||v===undefined?'—':new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',maximumFractionDigits:a==='XRP'?5:a==='SOL'?3:2}).format(v);
const pct=v=>v===null||v===undefined?'—':`${v>=0?'+':''}${Number(v).toFixed(3)}%`;
const f=(v,d=2)=>v===null||v===undefined||!Number.isFinite(+v)?'—':Number(v).toFixed(d);
const clock=iso=>iso?new Date(iso).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'}):'—';
const seconds=s=>s===null||s===undefined?'—':`${String(Math.floor(Math.max(0,s)/60)).padStart(2,'0')}:${String(Math.floor(Math.max(0,s)%60)).padStart(2,'0')}`;
const signalClass=s=>s==='UP'?'up':s==='DOWN'?'down':'wait';
const gainClass=n=>n>0?'positive':n<0?'negative':'neutral';
const get=async url=>{const r=await fetch(url);if(!r.ok)throw Error((await r.text()).slice(0,220));return r.json();};
const send=async(url,method,body)=>{const r=await fetch(url,{method,headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});if(!r.ok){const e=await r.json().catch(()=>({detail:r.statusText}));throw Error(typeof e.detail==='string'?e.detail:JSON.stringify(e.detail));}return r.json();};
let state=null, selected='BTC', interval=60, ws=null, reconnectTimer=null, chart=null, candleSeries=null, volSeries=null, targetLine=null, markerPlugin=null;
let chartRequest=0, historical=[], latestRecords=[], lastHistoryAt=0, lastChartAt=0, awaitingFirstData=true;
let fallback=null, lastScalpProofAt=0, lastLearningHistoryAt=0;
let alertEnabled=localStorage.getItem('quarter_alerts')==='on', lastAlerts={}, lastSignal={}, alertCooldown=60;
let alertSound=localStorage.getItem('quarter_sound')==='on', alertQuiet=localStorage.getItem('quarter_quiet')==='on';
let allowedAlerts=Object.fromEntries(ASSETS.map(a=>[a,localStorage.getItem('quarter_alert_'+a)!=='off']));
alertCooldown=Number(localStorage.getItem('quarter_cooldown')||'60');
let sourceForForm='manual', discoveredSeries=null;
const notify=msg=>{const t=$('toast');t.textContent=msg;t.hidden=false;clearTimeout(notify.handle);notify.handle=setTimeout(()=>t.hidden=true,4200);};

function renderCards(){
 if(!state)return;
 $('cards').innerHTML=ASSETS.map(a=>{const x=state.assets[a],up=x.features?.returns?.['60'],ctx=x.market,tf=x.target_analysis||{},ref=tf.reference??ctx?.target;
  return `<button class="asset-card ${selected===a?'selected':''}" data-asset="${a}" aria-label="Select ${a} chart">
   <div class="asset-top"><div class="asset-id"><span class="asset-bubble">${a==='BTC'?'₿':a==='ETH'?'Ξ':a==='SOL'?'◎':'X'}</span><span class="asset-name">${a}<span class="asset-tag">/ USD</span></span></div><span class="age-tag">${x.data_age===null?'no ticks':x.data_age+'s ago'}</span></div>
   <div class="asset-price">${money(x.price,a)}</div><div class="price-return ${gainClass(up)}">${pct(up)} <span class="age-tag">/ last 60s</span></div>
   <div class="asset-divider"></div><div class="card-bottom"><div class="card-stat"><small>${ctx?(tf.proxy?'COINBASE TARGET PROXY':ctx.target===null?'REFERENCE UNAVAILABLE':'MARKET TARGET'):'NO MARKET TARGET'}</small><strong>${ctx?(ref===null||ref===undefined?'—':(tf.proxy?'≈ ':'')+money(ref,a)):'Auto-finding…'}</strong><div style="font-size:10px;color:#788da6;margin-top:6px">${ctx?seconds(x.seconds_left)+' left':'—'}</div></div>
   <div class="card-stat" style="text-align:right"><small>15M TECHNICAL LEAN · ${x.strength}/100</small><span class="signal-pill ${signalClass(x.outlook)}">${esc(x.outlook)}</span><div style="font-size:10px;color:#7f94ac;margin-top:5px">${esc(x.outlook_quality||'INSUFFICIENT')} · NOT SETTLEMENT</div></div></div>
   <div class="card-foot"><strong style="color:#c9d9ea">Kalshi outcome:</strong> <span class="signal-pill ${signalClass(x.action)}">${x.action}</span> <span style="color:#8199af">${x.action==='WAIT'?'No verified contract call':esc(x.preference)}</span><br>${esc(x.reason||'Awaiting calculation')}<div class="target-card-foot">${tf.side==='YES'||tf.side==='NO'?`TARGET SCENARIO: ${esc(tf.side)} / ${esc(tf.price_direction)} (${esc(tf.quality)})`:esc(tf.reason||'Auto-tracking the market')}</div></div>
  </button>`;
 }).join('');
 document.querySelectorAll('.asset-card').forEach(e=>e.onclick=()=>selectAsset(e.dataset.asset));
}
function selectAsset(asset){if(asset!==selected)$('scalpEntry').value='';selected=asset;renderCards();renderDetails();renderVerdict();renderWindowTimeline();
 const scalp=state?.assets?.[asset]?.scalp;
 if(scalp?.side)$('scalpSide').value=scalp.side;
 else $('scalpSide').value='YES';
 renderScalp();renderLearning();renderTargetForecasts();loadChart(true);}
function renderTargetForecasts(){
 if(!state)return;
 $('targetForecastGrid').innerHTML=ASSETS.map(a=>{
   const x=state.assets[a],t=x.target_analysis||{},m=x.market;
   const ref=t.reference===null||t.reference===undefined?'—':(t.proxy?'≈ ':'')+money(t.reference,a);
   const side=t.side==='YES'||t.side==='NO'?t.side+' / '+t.price_direction:'WAIT';
   const source=t.proxy?'COINBASE PROXY':t.reference_kind==='CONTRACT_STRIKE'?'CONTRACT STRIKE':'UNAVAILABLE';
   return `<button class="target-tile ${a===selected?'selected':''}" data-target-asset="${a}">
    <div class="target-tile-top"><strong>${a}</strong><small>${esc(source)}</small></div>
    <div class="target-tile-side ${signalClass(t.price_direction)}">${esc(side)}</div>
    <div class="target-tile-row"><span>Reference</span><strong>${ref}</strong></div>
    <div class="target-tile-row"><span>Time left</span><strong>${seconds(t.seconds_left)}</strong></div>
    <div class="target-tile-row"><span>Movement scale</span><strong>${money(t.expected_move_dollars,a)}</strong></div>
    <div class="target-tile-row"><span>Gap to reference</span><strong>${money(t.gap_dollars,a)}</strong></div>
    <p>${esc(m?.market_ticker||state.market_sync?.[a]||'Looking up contract')}</p>
    <div class="target-tile-note">${esc(t.reason||'Awaiting current contract')}</div>
   </button>`;
 }).join('');
 document.querySelectorAll('[data-target-asset]').forEach(el=>el.onclick=()=>selectAsset(el.dataset.targetAsset));
}
function renderVerdict(){
 if(!state)return;const name=state.clearest,body=$('verdictBody');
 if(!name){
 const proxyChoices=ASSETS.map(a=>({asset:a, v:state.assets[a], t:state.assets[a].target_analysis||{}}))
  .filter(x=>x.t.side==='YES'||x.t.side==='NO')
  .sort((a,b)=>Math.abs(b.t.margin_in_volatility||0)-Math.abs(a.t.margin_in_volatility||0));
 if(proxyChoices.length){const {asset,v,t}=proxyChoices[0];
 body.innerHTML=`<div class="eyebrow">TARGET-AWARE SCENARIO · ${t.proxy?'COINBASE PROXY':'UNVERIFIED SETTLEMENT'}</div>
 <div class="verdict-asset">${esc(asset)} <span class="signal-pill ${signalClass(t.price_direction)} verdict-badge">${esc(t.side)} / ${esc(t.price_direction)}</span></div>
 <p>${seconds(t.seconds_left)} remaining · Reference ${t.proxy?'≈ ':''}${money(t.reference,asset)}</p>
 <p style="margin-top:13px">${esc(t.reason)}</p>
 <p style="margin-top:16px"><strong>Official Kalshi outcome: WAIT.</strong> Reference-source mismatch and uncalibrated forecast; not a validated contract prediction. Scalp Radar remains separate.</p>`;return;}
 const leader=state.outlook_leader, x=leader?state.assets[leader]:null;
 body.innerHTML=`<div class="eyebrow">15-MINUTE DIRECTIONAL OUTLOOK · NOT A KALSHI SETTLEMENT CALL</div>${x?`<div class="verdict-asset">${esc(leader)} <span class="signal-pill ${signalClass(x.outlook)} verdict-badge">${esc(x.outlook)} LEAN</span></div><p>${x.strength}/100 evidence strength — NOT win probability.</p><p>Signals: ${(x.supporting||[]).map(esc).join(' · ')}</p>`:'<div class="empty-head">No strong directional lean.</div>'}<p><strong>Market-specific call: WAIT.</strong> ${esc(x?.reason||'Missing a verified current contract or supporting evidence.')}</p><p style="color:#6e849b;margin-top:24px">Price momentum does not establish how a Kalshi contract will settle.</p>`;return;}
 const x=state.assets[name];body.innerHTML=`<div class="eyebrow">STRONGEST QUALIFYING SIGNAL</div><div class="verdict-asset">${name} <span class="signal-pill ${signalClass(x.action)} verdict-badge">${x.action}</span></div><div class="verdict-signal">${esc(x.market?.title||'Market')} · ${seconds(x.seconds_left)} remaining</div><div class="tiny-label">MARKET OUTCOME</div><div style="font-size:24px;font-weight:750;margin-top:8px">${esc(x.preference)}</div><div class="verdict-evidence"><span>Evidence strength (not win probability)</span><strong>${x.strength}/100</strong></div><div class="evidence-bar"><div style="width:${x.strength}%"></div></div><div class="verdict-note"><strong style="color:#d9e5f2">Why:</strong> ${esc(x.reason)}<br><br><strong style="color:#d9e5f2">Main uncertainty:</strong> ${esc(x.conflicting?.[0]||'Uncalibrated outcome model')}<br><br><strong style="color:#d9e5f2">Invalidation:</strong> Trend loses alignment or price moves back across the target.</div>`;
}
function renderCross(){if(!state)return;const b=state.cross_market?.breadth;
 $('marketBreadth').innerHTML=b===null?'Insufficient data':`<span class="${gainClass(b)}">${b>0.25?'Bullish':b<-.25?'Bearish':'Mixed'}</span> <span style="font-size:11px;color:#7c90ab">${f(b,2)} breadth</span>`;
 const rs=state.cross_market?.relative_strength||{},rank=ASSETS.filter(a=>rs[a]!==null&&rs[a]!==undefined).sort((a,b)=>rs[b]-rs[a]);
 $('relativeLeader').innerHTML=rank.length?`${rank[0]} <span style="font-size:11px;color:#85a0b9">${f(rs[rank[0]],2)}σ</span>`:'Warming up';
 const co=state.cross_market?.correlations||{};
 $('matrix').innerHTML=`<table class="correlation"><thead><tr><th></th>${ASSETS.map(a=>`<th>${a}</th>`).join('')}</tr></thead><tbody>${ASSETS.map(a=>`<tr><th>${a}</th>${ASSETS.map(b=>{let v=co[a]?.[b];return `<td class="${v!==null&&v!==undefined?(v>.6?'strong':v<-.3?'inverse':''):''}">${v===null||v===undefined?'—':f(v,2)}</td>`;}).join('')}</tr>`).join('')}</tbody></table>`;
}
function renderDetails(){if(!state)return;const x=state.assets[selected],ft=x.features||{},r=ft.returns||{};
 $('detailsTitle').textContent=`${selected} — signal anatomy`;
 const ta=x.target_analysis||{};
 $('selectedReason').textContent=`Target-side scenario: ${ta.side||'WAIT'} / ${ta.price_direction||'WAIT'} (${ta.quality||'UNAVAILABLE'}). ${ta.reason||''} Technical lean: ${x.outlook}. Official market call: ${x.action}. ${x.reason||''}`;
 const vals=[['15M PRICE OUTLOOK',x.outlook],['OUTLOOK QUALITY',x.outlook_quality],['CURRENT BIAS',x.direction],['60S RETURN',pct(r['60'])],['3M RETURN',pct(r['180'])],['RSI (14)',f(ft.rsi14,1)],['EMA 8 / 21',f(ft.ema8,selected==='BTC'?1:3)+' / '+f(ft.ema21,selected==='BTC'?1:3)],['TARGET DISTANCE',x.normalized_gap===null?'—':f(x.normalized_gap,2)+'σ'],['SECONDS LEFT',seconds(x.target_analysis?.seconds_left)],['MOVE NEEDED / MIN',money(x.target_analysis?.required_move_per_minute,selected)],['DATA AGE',x.data_age===null?'—':x.data_age+'s'],['SEQUENCE GAP',x.integrity_gap?'Flagged':'None noted'],['TICKS',x.ticks_processed]];
 $('metrics').innerHTML=vals.map(([k,v])=>`<div class="metric"><div class="metric-label">${esc(k)}</div><div class="metric-value">${esc(v)}</div></div>`).join('');
 $('supporting').innerHTML=(x.supporting||[]).map(p=>`<div>+ ${esc(p)}</div>`).join('');
 $('conflicting').innerHTML=(x.conflicting||[]).map(p=>`<div>– ${esc(p)}</div>`).join('');
 const m=x.market;
 $('marketSummary').innerHTML=m?`<strong>${esc(m.title)}</strong><br>${m.target===null?(x.target_analysis?.reference!==null?'Coinbase opening-minute proxy ≈ '+money(x.target_analysis.reference,selected)+' — NOT the official CF index average':'Official opening CF index average unavailable'):'Target '+money(m.target,selected)} · comparison ${esc(m.comparator)} · ${seconds(x.seconds_left)} remaining · ${esc(m.source)}<br>Settlement: ${esc(m.settlement_source)} ${x.settlement_mismatch?'<span style="color:var(--amber)">⚠ Reference feed differs from Coinbase</span>':''}<br>Rules: ${m.verified_rules?'User-confirmed':'UNCONFIRMED — WAIT'} · Candle: exchange history / partial locally built live bar`:"<strong>No market configured.</strong> Add the target and the actual observation/cutoff time to enable market-specific analysis. Momentum alone is not a settlement prediction.";
}
function renderWindowTimeline(){if(!state)return;const x=state.assets[selected],m=x.market;
 if(!m){$('windowTiming').textContent=state.market_sync?.[selected]||'No exact market window configured';$('windowProgress').style.width='0%';return;}
 const st=Date.parse(m.start_at),ed=Date.parse(m.cutoff_at),at=Date.parse(state.timestamp);const fraction=Math.max(0,Math.min(1,(at-st)/(ed-st)));
 $('windowProgress').style.width=(fraction*100).toFixed(1)+'%';$('windowTiming').textContent=clock(m.start_at)+' → '+clock(m.cutoff_at)+' · '+seconds(x.seconds_left)+' left';}
function renderMeta(){if(!state)return;
 const mode=state.mode.toLowerCase();$('modeTag').textContent=state.mode;$('modeTag').className='mode-pill '+mode;
 $('providerTag').textContent=state.provider;
 const live=ASSETS.filter(a=>state.assets[a].status==='LIVE');
 const st=$('systemStatus');st.innerHTML=`<span class="pulse ${live.length>=3?'connected':''}"></span>${live.length}/4 price feeds fresh`;
 $('lastUpdate').textContent='Analyzed '+clock(state.timestamp);renderWindowTimeline();
 const notice=$('modeNotice');notice.hidden=state.mode==='LIVE';if(!notice.hidden)notice.textContent=state.mode==='DEMO'?'DEMO MODE: All prices and market targets are synthetic. Predictions are excluded from real history and evaluation.':'REPLAY MODE: Recorded ticks only. Replay outputs are excluded from live performance metrics.';
 const n=$('feedNotice'),stale=ASSETS.filter(a=>['STALE','RECONNECTING'].includes(state.assets[a].status));
 n.hidden=!stale.length;if(stale.length)n.textContent=`⚠ ${stale.join(', ')} feed${stale.length>1?'s':''} stale or reconnecting. Affected predictions are automatically WAIT. Never infer live prices from a frozen chart.`;
}
function processState(s){state=s;awaitingFirstData=false;renderMeta();renderCards();renderDetails();renderVerdict();renderCross();renderScalp();renderLearning();renderTargetForecasts();scalpSignalAlert(s);$('activeAsset').textContent=selected;$('chartCurrent').textContent=money(s.assets[selected].price,selected);handleAlerts(s);
 const now=Date.now();if(now-lastChartAt>2000){lastChartAt=now;loadChart(false);}if(now-lastHistoryAt>20000){lastHistoryAt=now;refreshHistory();}if(now-lastScalpProofAt>15000){lastScalpProofAt=now;loadScalpProof();}if(now-lastLearningHistoryAt>15000&&document.querySelector('.learn-audit')?.open){lastLearningHistoryAt=now;loadLearningHistory();}}
function processPriceTick(frame){
 // Immediate display only. Historical signals/indicator scores never change
 // without a full evidence snapshot calculated by the server.
 if(!state||!frame.prices)return;
 for(const a of ASSETS){
  const tick=frame.prices[a], x=state.assets[a];
  if(!tick||!x)continue;
  x.price=tick.price;x.data_age=tick.data_age;x.status=tick.status;
  const card=document.querySelector(`.asset-card[data-asset="${a}"]`);
  if(card){const price=card.querySelector('.asset-price');if(price)price.textContent=money(tick.price,a);
   const age=card.querySelector('.age-tag');if(age)age.textContent=tick.data_age===null?'no ticks':tick.data_age+'s ago';}
 }
 const live=state.assets[selected];
 if(live)$('chartCurrent').textContent=money(live.price,selected);
}
function connect(){clearTimeout(reconnectTimer);const protocol=location.protocol==='https:'?'wss:':'ws:';ws=new WebSocket(`${protocol}//${location.host}/ws`);
 ws.onmessage=ev=>{try{const snapshot=JSON.parse(ev.data);if(snapshot.type==='price_tick')processPriceTick(snapshot);else processState(snapshot);}catch(err){console.error('Snapshot rendering failed',err);}};
 ws.onclose=()=>{if($('lastUpdate'))$('lastUpdate').textContent='Connection lost — reconnecting';reconnectTimer=setTimeout(connect,2000+Math.random()*1000);};
 ws.onerror=()=>ws.close();
}
function handleAlerts(s){if(!alertEnabled||alertQuiet)return;for(const a of ASSETS){if(!allowedAlerts[a])continue;const x=s.assets[a],sig=x.action;if(sig==='WAIT'){lastSignal[a]='WAIT';continue;}if(lastSignal[a]===sig)continue;lastSignal[a]=sig;const now=Date.now();if(now-(lastAlerts[a]||0)<alertCooldown*1000)continue;lastAlerts[a]=now;
  const msg=`${a} ${sig} • ${x.preference} • strength ${x.strength}/100 • ${seconds(x.seconds_left)} left. ${x.reason}`;notify(msg);
  if('Notification' in window && Notification.permission==='granted')new Notification(`QUARTER / ${a} ${sig}`,{body:msg});
  if(alertSound){try{const ac=new (window.AudioContext||window.webkitAudioContext)(),osc=ac.createOscillator(),vol=ac.createGain();osc.frequency.value=740;vol.gain.value=.04;osc.connect(vol);vol.connect(ac.destination);osc.start();osc.stop(ac.currentTime+.12);osc.onended=()=>ac.close();}catch(_) {}}
 }}
// QUARTER Scalp Radar v1.3 — no orders or account connections.
const scalpPositions={};
for(const a of ASSETS){try{scalpPositions[a]=JSON.parse(localStorage.getItem('quarter_scalp_'+a)||'null');}catch(_){scalpPositions[a]=null;}}
const scalpAlerts={};
const scalpClass=s=>s==='ENTRY CANDIDATE'?'scalp-positive':s==='EARLY WATCH'?'scalp-warning':s==='MOVE UNDERWAY'?'scalp-negative':'scalp-dull';
const cents=p=>p===null||p===undefined||!Number.isFinite(Number(p))?'—':(Number(p)*100).toFixed(1)+'¢';
function renderScalp(){
 if(!state)return;
 $('scalpCards').innerHTML=ASSETS.map(a=>{
  const x=state.assets[a].scalp||{},r=x.returns||{};
  return `<button class="scalp-mini ${selected===a?'active':''}" data-scalp-asset="${a}" type="button"><div class="scalp-mini-top"><strong>${a}</strong><span class="scalp-mini-label">${esc(x.bias||'—')}</span></div><div class="scalp-mini-status ${scalpClass(x.status)}">${esc(x.status||'WARMING UP')}</div><div class="scalp-mini-foot">5s ${pct(r['5'])} · 15s ${pct(r['15'])}</div><div class="scalp-mini-foot">${x.quote?`${esc(x.quote.age)}s Kalshi quote`:'Kalshi quote not available'}${x.trigger_age_seconds===null?'':` · ${Math.round(x.trigger_age_seconds)}s from trigger`}</div></button>`;
 }).join('');
 document.querySelectorAll('[data-scalp-asset]').forEach(el=>el.onclick=()=>selectAsset(el.dataset.scalpAsset));
 const data=state.assets[selected],x=data.scalp||{},r=x.returns||{},reasons=x.reasons||[],blocks=x.blockers||[],risks=x.risks||[];
 $('scalpSelected').textContent=selected;
 const headline= x.status==='ENTRY CANDIDATE'?`Early ${esc(x.bias)} → ${esc(x.side)} scalp candidate`:x.status==='EARLY WATCH'?`Early ${esc(x.bias)} shift: watch for entry`:x.status==='MOVE UNDERWAY'?'Move underway — chasing risk':esc(x.status||'SCANNING');
 $('scalpSummary').innerHTML=`<div class="scalp-big ${scalpClass(x.status)}">${headline}</div><div class="scalp-micro-grid">${[['5s',pct(r['5'])],['15s',pct(r['15'])],['30s',pct(r['30'])],['60s',pct(r['60'])]].map(([k,v])=>`<div><span>${k.toUpperCase()} PRICE MOVE</span><strong>${esc(v)}</strong></div>`).join('')}</div>
 <p>Early-shift evidence: <strong>${Number(x.strength)||0}/100</strong> (not probability). Shift age: <strong>${x.trigger_age_seconds===null?'—':f(x.trigger_age_seconds,0)+'s'}</strong>. Observation cutoff: <strong>${seconds(x.seconds_left)}</strong>.</p>
 ${x.status==='ENTRY CANDIDATE'?`<div class="scalp-entry-price"><strong>CONDITIONAL ENTRY SCOUT:</strong> Look at ${esc(x.side)} quoted ask ${cents(x.buy_ask)}. Current same-side cash-out bid ${cents(x.sell_bid)} (spread ${f(x.spread_cents,1)}¢). These are snapshots—not guaranteed fills or a positive-value estimate. Check actual Kalshi quotes and fees first.</div>`:''}
 ${reasons.length?`<ul class="scalp-bullets">${reasons.map(t=>`<li>${esc(t)}</li>`).join('')}</ul>`:'<p>Waiting for a fresh price-direction shift in the shortest windows.</p>'}
 ${blocks.length?`<p class="scalp-warning"><strong>Why not an entry candidate:</strong> ${blocks.map(esc).join(' · ')}</p>`:''}
 ${risks.length?`<p class="scalp-warning"><strong>Risks:</strong> ${risks.map(esc).join(' · ')}</p>`:''}
 ${data.target_analysis?.reference!==null?`<p><strong>15M target-side scenario:</strong> ${esc(data.target_analysis.side)} / ${esc(data.target_analysis.price_direction)}, ${seconds(data.target_analysis.seconds_left)} remain; ${esc(data.target_analysis.proxy?'Coinbase reference PROXY — not Kalshi official limit':'Contract strike reference')}. This is not a scalp entry command.</p>`:''}
 <p class="fineprint">v1.4 scanner rules restored: 5s and 15s agreement, 30s tick history, and completed-minute volatility. Built from live Coinbase ticks, NOT the CF Benchmarks settlement index. The early trigger deliberately precedes EMA confirmation; false starts and reversals are expected. Signals are not historically validated.</p>`;
 renderScalpQuoteAndPosition();
}

// Model scores are deliberately NOT labeled a probability; all forecasts are
// trained on frozen, historically observed inputs and need future verification.
function renderLearning(){
 if(!state)return;
 const stats=state.learning||{},models=stats.horizon_validation||{},status=stats.model_status||'COLLECTING';
 $('learningStatus').textContent=status+(stats.model_id?' · #'+stats.model_id:'');
 const labels=stats.labels||{};
 $('learningMeta').innerHTML=`<strong>${Number(stats.samples||0).toLocaleString()}</strong> frozen real-price samples · <strong>${Number(labels.OBSERVED||0).toLocaleString()}</strong> observed future labels · <strong>${Number(stats.distinct_windows||0)}</strong> UTC 15-minute blocks · model ${esc(stats.version||'warming up')}${stats.model_age_seconds!==null&&stats.model_age_seconds!==undefined?' · '+Math.round(stats.model_age_seconds/60)+'m old':''}`;
 $('learningTiles').innerHTML=ASSETS.map(a=>{
  const x=state.assets[a]?.learned||{},hs=x.horizons||{},selectedClass=selected===a?'selected':'';
  return `<button class="learning-tile ${selectedClass}" data-learning-asset="${a}" type="button"><div class="learning-tile-title"><strong>${esc(a)}</strong><small>${esc(x.status||'COLLECTING')}</small></div><div class="learning-forecast-row">${[15,30,60].map(h=>{
    const p=hs[String(h)]||{};
    return `<div><span>${h}s</span><strong class="${signalClass(p.bias)}">${esc(p.bias||'—')}</strong><small>${p.model_score===undefined?'No model':f(p.model_score,1)+'/100 raw'}</small></div>`;
  }).join('')}</div><p>${esc(x.reason||'Waiting for observations')}</p></button>`;
 }).join('');
 document.querySelectorAll('[data-learning-asset]').forEach(el=>el.onclick=()=>selectAsset(el.dataset.learningAsset));
 const report=Object.entries(models).map(([h,r])=>{
  const ac=r.accuracy===undefined?'—':(r.accuracy*100).toFixed(1)+'%';
  const baseline=r.momentum_baseline_accuracy===undefined?'—':(r.momentum_baseline_accuracy*100).toFixed(1)+'%';
  const brier=r.brier===undefined?'—':f(r.brier,3);
  return `<div><strong>${h}s • ${esc(r.status||'—')}</strong><small>${esc(r.why||'')}</small><span>${r.validation_n||0} held-out asset/window samples · directional accuracy ${ac} vs momentum ${baseline} · uncalibrated Brier ${brier}</span></div>`;
 }).join('');
 const fw=stats.forward||{};
 const forward=[15,30,60].map(h=>{const m=fw[String(h)]||{};
  return `${h}s: ${m.n||0} independent forward samples, ${m.direction_accuracy===null||m.direction_accuracy===undefined?'accuracy pending':(100*m.direction_accuracy).toFixed(1)+'% correct'}`;
 }).join(' · ');
 const qf=stats.quote_forward||{};
 const qfText=[15,30,60].map(h=>{const m=qf[String(h)]||{};
  return `${h}s: ${m.n||0} marks${m.gross_bid_above_entry_ask_fraction===null||m.gross_bid_above_entry_ask_fraction===undefined?'':', '+(100*m.gross_bid_above_entry_ask_fraction).toFixed(1)+'% best bids above initial ask (gross)'}`;
 }).join(' · ');
 $('learningReview').innerHTML=`<div class="learning-review-grid">${report||'<p>No trained model yet. QUARTER needs at least 24 distinct 15-minute blocks (roughly 6 hours of clean continuous live data) before a first chronological validation attempt.</p>'}</div><p><strong>Post-deployment Coinbase audit:</strong> ${esc(forward)}.</p><p><strong>Kalshi quote marks:</strong> ${esc(qfText)}. Same contract, later top bid versus recorded earlier ask, at least 1 shown contract. NOT after fees, slippage or guaranteed executable liquidity.</p>`;
}

async function loadLearningHistory(){
 try{
   const response=await get('/api/learning/history?limit=15');
   const rows=response.observations||[];
   $('learningHistory').innerHTML=rows.length?`<div class="table-scroll"><table class="history-table"><thead><tr><th>OBSERVED</th><th>ASSET</th><th>PRICE</th><th>15s</th><th>30s</th><th>60s</th><th>CONTRACT</th></tr></thead><tbody>${rows.map(r=>`<tr><td>${esc(new Date(r.observed_at*1000).toLocaleTimeString())}</td><td>${esc(r.asset)}</td><td>${money(r.price,r.asset)}</td><td>${esc(r.labels['15'])}</td><td>${esc(r.labels['30'])}</td><td>${esc(r.labels['60'])}</td><td>${esc(r.ticker||'No quote')}</td></tr>`).join('')}</tbody></table></div><p class="fineprint">Original feature snapshots are stored immutably in SQLite. Labels are added separately after future price observations.</p>`:'No live learning observations saved yet. Leave MODE=live running with fresh BTC, ETH, SOL and XRP feeds.';
 }catch(err){$('learningHistory').textContent='Cannot read learning history: '+err.message;}
}
function marketQuote(){return state?.assets?.[selected]?.scalp?.quote||null;}
function saveScalpPosition(asset,position){
 scalpPositions[asset]=position;
 if(position)localStorage.setItem('quarter_scalp_'+asset,JSON.stringify(position));
 else localStorage.removeItem('quarter_scalp_'+asset);
}
function renderScalpQuoteAndPosition(){
 if(!state)return;
 const asset=selected,x=state.assets[asset].scalp||{},q=marketQuote(),m=state.assets[asset].market;
 const quoteLine=(side)=>{const b=q?.[side.toLowerCase()+'_bid'],a=q?.[side.toLowerCase()+'_ask'];return `${side} bid ${cents(b)} / ask ${cents(a)}`;};
 $('scalpLiveQuotes').innerHTML=q?
   `<strong>Live Kalshi ${esc(q.ticker)}</strong> · ${f(q.age,1)}s since fetch<br>${quoteLine('YES')}<br>${quoteLine('NO')}<br><span class="fineprint">Displayed top-of-market quotes; size, fill price, and fees may change.</span>`:
   `<span class="scalp-warning">No current Kalshi bid/ask snapshot for this asset. Add a market ticker and wait for market data; do not treat Coinbase prices as contract prices.</span>`;
 const p=scalpPositions[asset],output=$('scalpPositionStatus');
 if(!p){output.innerHTML='No manually tracked position. Record your actual filled price and quantity only after entering on Kalshi. This form does not execute anything.';return;}
 const activeMarket=!!(m?.market_ticker===p.ticker && Number(x.seconds_left)>0);
 const quoteUsable=!!(q&&q.ticker===p.ticker&&activeMarket);
 const bid=quoteUsable?q[p.side.toLowerCase()+'_bid']:null;
 const depth=quoteUsable?q[p.side.toLowerCase()+'_bid_size']:null;
 const grossCents=bid===null?null:(bid*100-p.entryCents)*p.qty;
 const netCents=grossCents!==null&&p.feesCents!==null?grossCents-p.feesCents*p.qty:null;
 const perContract=bid===null?null:bid*100-p.entryCents;
 const depthLow=depth!==null&&depth<p.qty;
 let verdict='HOLDING — MONITOR';let warning='';
 if(!activeMarket){verdict='VERIFY CONTRACT STATUS';warning='The tracked contract is not the currently active tracked window. Do not use successor-market prices to value this position.';}
 else if(!q){verdict='QUOTE UNAVAILABLE';warning='Cannot assess cash-out without an active bid. Check Kalshi directly.';}
 else if(depthLow){verdict='CHECK DEPTH';warning='Top bid size is smaller than your contract count; displayed P&L may not be executable.';}
 else if(perContract>=p.tpCents){verdict='TAKE-PROFIT WATCH';warning='Available best bid reached your chosen gross profit trigger; verify depth and all fees before selling.';}
 else if(perContract<=-p.slCents){verdict='STOP-LOSS WATCH';warning='Available best bid reached your chosen gross loss limit; verify your actual cash-out quote.';}
 else if(x.seconds_left!==null&&x.seconds_left<=60){verdict='TIME EXIT WATCH';warning='Less than a minute before cutoff; the ability to sell may disappear.';}
 else if(x.bias!=='NEUTRAL'&&x.bias!==(p.side===(m?.comparator==='lt'||m?.comparator==='lte'?'NO':'YES')?'UP':'DOWN')){
   verdict='REVERSAL WATCH';warning='Current micro-momentum opposes the price direction implied by your position. This can be noisy.';
 }
 output.innerHTML=`<div class="scalp-position-top"><strong>${esc(verdict)}</strong> · ${esc(p.side)} ${p.qty} contract${p.qty===1?'':'s'}<br><span class="fineprint">${esc(p.ticker)} · Entered ${p.entryCents.toFixed(1)}¢</span></div>
 <div class="scalp-micro-grid"><div><span>AVAILABLE BID</span><strong>${cents(bid)}</strong></div><div><span>GROSS CHANGE / CONTRACT</span><strong class="${gainClass(perContract)}">${perContract===null?'—':(perContract>=0?'+':'')+perContract.toFixed(1)+'¢'}</strong></div><div><span>GROSS CASH-OUT P&L</span><strong class="${gainClass(grossCents)}">${grossCents===null?'—':(grossCents>=0?'+':'')+'$'+(grossCents/100).toFixed(2)}</strong></div><div><span>NET P&L (IF FEES GIVEN)</span><strong>${netCents===null?'Unknown':(netCents>=0?'+':'-')+'$'+(Math.abs(netCents)/100).toFixed(2)}</strong></div></div>
 ${warning?`<p class="scalp-warning">${esc(warning)}</p>`:''}
 <p class="fineprint">Best-bid marked value, not an execution guarantee. ${depth===null?'Depth unknown.':`Shown same-side bid size: ${f(depth,0)} contracts.`} ${p.feesCents===null?'Round-trip fees not provided.':'Net assumes the exact total per-contract fee you entered.'}</p>
 <button class="outline small scalp-clear" id="scalpClearPosition" type="button">Stop tracking this position</button>`;
 const clear=$('scalpClearPosition');if(clear)clear.onclick=()=>{saveScalpPosition(asset,null);renderScalpQuoteAndPosition();notify('Local position tracker cleared. No Kalshi sale was submitted.');};
}
function trackScalpEntry(ev){
 ev.preventDefault();if(!state)return;
 const asset=selected,m=state.assets[asset].market;
 if(!m?.market_ticker || state.assets[asset].seconds_left<=0){notify('Configure a current Kalshi contract ticker before tracking an entry.');return;}
 const side=$('scalpSide').value,entry=Number($('scalpEntry').value),qty=Number($('scalpQty').value),tp=Number($('scalpTp').value),sl=Number($('scalpSl').value);
 const feeRaw=$('scalpFees').value.trim(),fees=feeRaw===''?null:Number(feeRaw);
 if(!Number.isFinite(entry)||entry<=0||entry>=100||!Number.isInteger(qty)||qty<1||qty>100000||!Number.isFinite(tp)||tp<=0||!Number.isFinite(sl)||sl<=0||fees!==null&&(!Number.isFinite(fees)||fees<0)){
  notify('Enter a valid actual fill, whole-contract count, and positive TP/stop amounts.');return;
 }
 saveScalpPosition(asset,{ticker:m.market_ticker,side,entryCents:entry,qty,tpCents:tp,slCents:sl,feesCents:fees,enteredAt:new Date().toISOString()});
 renderScalpQuoteAndPosition();notify('Locally tracking manual entry only. QUARTER did NOT buy any contracts.');
}
function useCurrentScalpAsk(){
 const q=marketQuote(),side=$('scalpSide').value,ask=q?.[side.toLowerCase()+'_ask'];
 if(!Number.isFinite(ask)||ask<=0){notify('No fresh Kalshi ask for that side.');return;}
 $('scalpEntry').value=(ask*100).toFixed(1);
 notify('Quote copied as a draft. Replace with your actual Kalshi fill price before tracking.');
}
async function loadScalpProof(){
 try{
  const e=await get('/api/scalp/evaluation'),x=e.after_30s,y=e.after_60s;
  const val=v=>v===null?'Not enough data':(100*v).toFixed(0)+'%';
  $('scalpProof').innerHTML=`<div><span>FORWARD AUDIT</span><strong>${e.events} early events logged</strong></div>
   <div><span>30-SECOND DIRECTION FOLLOW-THROUGH</span><strong>${val(x.followthrough_rate)}</strong><small>${x.n} measured observations</small></div>
   <div><span>60-SECOND DIRECTION FOLLOW-THROUGH</span><strong>${val(y.followthrough_rate)}</strong><small>${y.n} measured observations</small></div>
   <div><span>60S GROSS BID ABOVE ENTRY ASK</span><strong>${val(y.gross_positive_best_bid_fraction)}</strong><small>${y.candidate_quote_samples} valid marks • fees ignored</small></div>
   <p>Prospective observations only, no historical accuracy invented. Underlying direction does not establish Kalshi profit. Signals can overlap.</p>`;
 }catch(err){$('scalpProof').textContent='Forward evaluation unavailable — '+err.message;}
}
function scalpSignalAlert(s){
 if(!alertEnabled||alertQuiet||s.mode!=='LIVE')return;
 for(const a of ASSETS){if(!allowedAlerts[a])continue;
  const x=s.assets[a].scalp;if(!x)continue;
  if(x.status!=='ENTRY CANDIDATE'){scalpAlerts[a]=null;continue;}
  const signature=(x.market_ticker||'')+'|'+x.bias+'|'+x.stage;
  if(scalpAlerts[a]===signature)continue;
  scalpAlerts[a]=signature;
  if(Date.now()-(lastAlerts['scalp_'+a]||0)<30000)continue;
  lastAlerts['scalp_'+a]=Date.now();
  notify(`${a}: early ${x.bias} → ${x.side} entry candidate; ask ${cents(x.buy_ask)}, spread ${f(x.spread_cents,1)}¢. Not validated.`);
  if('Notification' in window&&Notification.permission==='granted')new Notification(`QUARTER / ${a} early watch`,{body:`${x.bias} price shift, ${x.side} ask ${cents(x.buy_ask)}. Check Kalshi spread, fees and liquidity.`});
 }
}

function setupChart(){if(chart||fallback)return;if(!window.LightweightCharts){initFallback();return;}
 const c=$('chart');c.innerHTML='';const L=window.LightweightCharts;
 chart=L.createChart(c,{width:c.clientWidth,height:c.clientHeight,layout:{background:{type:'solid',color:'#0e1622'},textColor:'#8093ad',fontSize:11},
  grid:{vertLines:{color:'#1a2737'},horzLines:{color:'#1a2737'}},rightPriceScale:{borderColor:'#33465b'},timeScale:{borderColor:'#33465b',timeVisible:true,secondsVisible:false,shiftVisibleRangeOnNewBar:true},crosshair:{mode:1}});
 candleSeries=chart.addSeries(L.CandlestickSeries,{upColor:'#40d8ab',downColor:'#f06c80',borderVisible:false,wickUpColor:'#40d8ab',wickDownColor:'#f06c80',priceFormat:{type:'price',precision:5,minMove:.00001}});
 volSeries=chart.addSeries(L.HistogramSeries,{priceFormat:{type:'volume'},priceScaleId:''});
 volSeries.priceScale().applyOptions({scaleMargins:{top:.84,bottom:0}});
 if('ResizeObserver' in window)new ResizeObserver(()=>{if(chart&&c.clientWidth>0)chart.resize(c.clientWidth,c.clientHeight);}).observe(c);
}
function updatePriceLine(){if(!candleSeries||!state)return;
 if(targetLine){candleSeries.removePriceLine(targetLine);targetLine=null;}
 const t=state.assets[selected]?.target_analysis||{};
 const p=Number(t.reference ?? state.assets[selected]?.target);
 if(Number.isFinite(p)&&p>0)targetLine=candleSeries.createPriceLine({price:p,color:'#f7c779',lineWidth:2,lineStyle:2,axisLabelVisible:true,title:t.proxy?'Proxy target':'Target'});
}
async function loadChart(fit=false){const id=++chartRequest;setupChart();if(!chart&&!fallback)return;
 try{const data=await get(`/api/candles/${selected}?interval=${interval}`);if(id!==chartRequest)return;
  const bars=data.candles.filter(c=>Number.isFinite(+c.close)).map(c=>({time:c.time,open:c.open,high:c.high,low:c.low,close:c.close}));
  const volume=data.candles.map(c=>({time:c.time,value:c.volume,color:c.close>=c.open?'#248a74aa':'#a74a61aa'}));
  // Data can arrive during the request. Replace the series only on selection/interval change;
  // otherwise append/update the last candle to preserve zoom and crosshair position.
  const switched=fit||!historical.length||historical[0]?.pair!==selected||historical[0]?.interval!==interval;
  if(fallback){fallback.bars=bars;fallback.volume=volume;if(switched)fallback.offset=0;drawFallback();}
  else{
   if(switched){candleSeries.setData(bars);volSeries.setData(volume);if(bars.length)chart.timeScale().fitContent();}
   else if(bars.length){const last=bars[bars.length-1];candleSeries.update(last);volSeries.update(volume[volume.length-1]);}
   updatePriceLine();updateMarkers();
  }
  historical=[{pair:selected,interval},...bars];
 }catch(e){console.warn('Chart update:',e.message);}}


// Built-in Canvas fallback when an external chart CDN is blocked. This still uses
// real server candles, zoom/pan, crosshair, volume, cutoff target and prediction markers.
function initFallback(){
 const host=$('chart'),canvas=document.createElement('canvas');
 host.innerHTML='';host.appendChild(canvas);
 canvas.style.cssText='width:100%;height:100%;display:block;cursor:crosshair;touch-action:none';
 fallback={canvas,bars:[],volume:[],zoom:1,offset:0,cursor:null,drag:null};
 const point=e=>{const r=canvas.getBoundingClientRect();return {x:e.clientX-r.left,y:e.clientY-r.top};};
 canvas.addEventListener('wheel',e=>{e.preventDefault();fallback.zoom=Math.max(.25,Math.min(7,fallback.zoom*(e.deltaY<0?1.15:1/1.15)));fallback.offset=0;drawFallback();},{passive:false});
 canvas.addEventListener('pointerdown',e=>{canvas.setPointerCapture(e.pointerId);fallback.drag={x:point(e).x,offset:fallback.offset};});
 canvas.addEventListener('pointerup',()=>{fallback.drag=null;});
 canvas.addEventListener('pointercancel',()=>{fallback.drag=null;});
 canvas.addEventListener('pointerleave',()=>{fallback.cursor=null;drawFallback();});
 canvas.addEventListener('pointermove',e=>{fallback.cursor=point(e);if(fallback.drag){
  const visible=Math.max(15,Math.floor(80/fallback.zoom));const step=Math.max(3,(canvas.clientWidth-90)/visible);
  fallback.offset=Math.max(0,Math.min(Math.max(0,fallback.bars.length-visible),Math.round(fallback.drag.offset+(fallback.cursor.x-fallback.drag.x)/step)));
 }drawFallback();});
 canvas.addEventListener('dblclick',()=>{fallback.zoom=1;fallback.offset=0;drawFallback();});
 if('ResizeObserver'in window)new ResizeObserver(drawFallback).observe(host);
 drawFallback();
}
function drawFallback(){
 const x=fallback;if(!x||!x.canvas.isConnected)return;
 const canvas=x.canvas,w=canvas.clientWidth,h=canvas.clientHeight;if(!w||!h)return;
 const dpr=Math.min(2,window.devicePixelRatio||1);canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);
 const ctx=canvas.getContext('2d');ctx.setTransform(dpr,0,0,dpr,0,0);ctx.fillStyle='#0e1622';ctx.fillRect(0,0,w,h);
 ctx.font='11px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif';
 const L=16,R=76,TOP=27,PH=Math.max(100,Math.floor(h*.65)),VH=PH+14,VHEIGHT=h-VH-28;
 const visibleCount=Math.max(15,Math.floor(80/x.zoom));const end=Math.max(0,x.bars.length-x.offset),start=Math.max(0,end-visibleCount);
 const bars=x.bars.slice(start,end);if(!bars.length){ctx.fillStyle='#8297af';ctx.fillText('Waiting for completed historical candles and live updates…',L,h/2);return;}
 const plotW=w-L-R,step=plotW/bars.length;
 let low=Math.min(...bars.map(b=>b.low)),high=Math.max(...bars.map(b=>b.high));
 const padding=Math.max((high-low)*.13, high*.00005);low-=padding;high+=padding;
 const priceY=v=>TOP+(high-v)/(high-low)*(PH-TOP);
 ctx.strokeStyle='#243448';ctx.lineWidth=1;ctx.fillStyle='#748aa4';
 for(let i=0;i<=4;i++){const y=TOP+i*(PH-TOP)/4,val=high-i*(high-low)/4;ctx.beginPath();ctx.moveTo(L,y);ctx.lineTo(w-R+5,y);ctx.stroke();ctx.fillText(money(val,selected).replace('$',''),w-R+11,y+4);}
 ctx.fillStyle='#71849e';ctx.font='9px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif';
 for(let i=0;i<bars.length;i+=Math.max(1,Math.floor(bars.length/7))){const px=L+(i+.5)*step;ctx.fillText(new Date(bars[i].time*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'}),Math.min(w-65,px-20),h-10);}
 const maxVolume=Math.max(...bars.map((b,i)=>x.volume[start+i]?.value||0),1);
 bars.forEach((b,i)=>{
   const px=L+(i+.5)*step,bull=b.close>=b.open,color=bull?'#43deaf':'#f17b90';
   const top=Math.min(priceY(b.open),priceY(b.close)),bottom=Math.max(priceY(b.open),priceY(b.close));
   ctx.strokeStyle=color;ctx.fillStyle=color;ctx.lineWidth=Math.max(1,Math.min(1.5,step*.22));
   ctx.beginPath();ctx.moveTo(px,priceY(b.high));ctx.lineTo(px,priceY(b.low));ctx.stroke();
   ctx.fillRect(px-Math.max(1,step*.33),top,Math.max(1.4,step*.66),Math.max(1,bottom-top));
   const volume=x.volume[start+i]?.value||0;const bh=(volume/maxVolume)*Math.max(8,VHEIGHT);
   ctx.fillStyle=bull?'#286e62aa':'#863f54aa';ctx.fillRect(px-Math.max(1,step*.3),VH+VHEIGHT-bh,Math.max(1,step*.6),bh);
 });
 ctx.strokeStyle='#2c3f55';ctx.beginPath();ctx.moveTo(L,VH-3);ctx.lineTo(w-R,VH-3);ctx.stroke();
 const target=Number(state?.assets?.[selected]?.target_analysis?.reference ?? state?.assets?.[selected]?.target);
 if(Number.isFinite(target)&&target>0){const py=Math.max(TOP,Math.min(PH,priceY(target)));
   ctx.save();ctx.setLineDash([5,5]);ctx.strokeStyle='#efbf70';ctx.lineWidth=1.5;ctx.beginPath();ctx.moveTo(L,py);ctx.lineTo(w-R,py);ctx.stroke();ctx.restore();
   ctx.fillStyle='#f7c779';ctx.fillText('T '+money(target,selected).replace('$',''),w-R+7,Math.max(TOP+12,Math.min(PH-4,py-4)));}
 const hist=latestRecords.filter(m=>m.asset===selected&&m.action!=='WAIT');
 hist.forEach(r=>{const t=Math.floor(Date.parse(r.timestamp)/1000/interval)*interval;const idx=bars.findIndex(b=>b.time===t);if(idx<0)return;
   const px=L+(idx+.5)*step,up=r.action==='UP',py=priceY(up?bars[idx].low:bars[idx].high)+(up?8:-8);
   ctx.fillStyle=up?'#70f6d2':'#ff91ab';ctx.beginPath();ctx.moveTo(px,py+(up?8:-8));ctx.lineTo(px-5,py+(up?0:-0));ctx.lineTo(px+5,py+(up?0:-0));ctx.closePath();ctx.fill();});
 if(x.cursor&&x.cursor.x>=L&&x.cursor.x<=w-R&&x.cursor.y>=TOP&&x.cursor.y<=PH){
  const i=Math.max(0,Math.min(bars.length-1,Math.floor((x.cursor.x-L)/step))),b=bars[i],px=L+(i+.5)*step;
  ctx.save();ctx.setLineDash([3,4]);ctx.strokeStyle='#a7b8c999';ctx.beginPath();ctx.moveTo(px,TOP);ctx.lineTo(px,VH+VHEIGHT);ctx.moveTo(L,x.cursor.y);ctx.lineTo(w-R,x.cursor.y);ctx.stroke();ctx.restore();
  ctx.fillStyle='#172d41';ctx.fillRect(L+6,TOP+4,Math.min(290,plotW-10),21);ctx.fillStyle='#d9e7f2';ctx.font='11px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif';
  ctx.fillText(`${new Date(b.time*1000).toLocaleTimeString()}  O:${f(b.open,2)} H:${f(b.high,2)} L:${f(b.low,2)} C:${f(b.close,2)}`,L+12,TOP+18);
 }
 ctx.font='9px -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif';ctx.fillStyle='#56718a';ctx.fillText('SCROLL TO ZOOM · DRAG TO PAN · HOVER FOR OHLC · DOUBLE CLICK TO RESET',L,h-29);
}

const toLocalInput=iso=>{if(!iso)return'';const d=new Date(iso);if(Number.isNaN(+d))return'';const local=new Date(+d-d.getTimezoneOffset()*60000);return local.toISOString().slice(0,16);};
function openMarket(){sourceForForm='manual';discoveredSeries=null;$('formMessage').textContent='';$('lookupResult').hidden=true;
 const m=state?.assets?.[selected]?.market;
 $('m_asset').value=m?.asset||selected;$('m_title').value=m?.title||`${selected} 15-minute price outcome`;
 $('m_target').value=m?.target||'';$('m_comp').value=m?.comparator||'gt';
 const now=Date.now(),start=Math.floor(now/900000)*900000,end=start+900000;
 $('m_start').value=toLocalInput(m?.start_at||new Date(start).toISOString());$('m_cutoff').value=toLocalInput(m?.cutoff_at||new Date(end).toISOString());
 $('m_tradeclose').value=toLocalInput(m?.trading_close_at);$('m_yesask').value=m?.yes_ask||'';$('m_noask').value=m?.no_ask||'';
 $('m_method').value=m?.settlement_method||'spot';$('m_avg').value=toLocalInput(m?.averaging_start_at);
 $('avgGroup').hidden=$('m_method').value!=='average';$('m_settle').value=m?.settlement_source||'Unverified';
 $('m_ticker').value=m?.market_ticker||'';$('lookupTicker').value=m?.market_ticker||'';$('m_url').value=m?.market_url||'';
 $('m_rules').value=m?.rules||'';discoveredSeries=m?.series_ticker||null;$('m_auto').checked=!!m?.auto_follow;$('m_verified').checked=!!m?.verified_rules;$('m_feedmatch').checked=!!m?.reference_feed_matches_chart;sourceForForm=m?.source==='demo'?'manual':m?.source||'manual';
 $('modalBackdrop').hidden=false;
}
function closeMarket(){$('modalBackdrop').hidden=true;}
async function lookUpKalshi(ticker){const el=$('lookupResult');el.hidden=false;el.textContent='Loading Kalshi public metadata…';try{
 const m=await get('/api/kalshi/lookup?ticker='+encodeURIComponent(ticker));
 sourceForForm='kalshi_review';discoveredSeries=m.series_ticker||discoveredSeries;
 $('m_ticker').value=m.ticker||'';$('m_title').value=m.title||'';
 // A relative-average market has no fixed floor strike. NEVER reuse the previous
 // contract's target as the next contract's opening CF Benchmarks average.
 const paired=m.settlement_method_hint==='paired_averages';
 $('m_target').value=paired||m.floor_strike===null||m.floor_strike===undefined?'':m.floor_strike;
 if(m.close_time){
   $('m_cutoff').value=toLocalInput(m.close_time); // provisional: validate observation against rules
   $('m_tradeclose').value=toLocalInput(m.close_time);
 }else{ $('m_cutoff').value=''; $('m_tradeclose').value=''; }
 if(paired&&m.close_time){
   // ONLY a 15-minute display draft: validate starting observation against
   // exact contract text before checking the user's verification box.
   $('m_start').value=toLocalInput(new Date(Date.parse(m.close_time)-15*60000).toISOString());
 }else if(m.open_time){$('m_start').value=toLocalInput(m.open_time);}
 else{$('m_start').value='';}
 if(m.comparison_hint)$('m_comp').value=m.comparison_hint;
 $('m_method').value=paired?'paired_averages':'spot';$('avgGroup').hidden=true;
 $('m_yesask').value=m.yes_ask_dollars||'';$('m_noask').value=m.no_ask_dollars||'';
 $('m_rules').value=[m.rules_primary,m.rules_secondary].filter(Boolean).join('\n');
 $('m_verified').checked=false;$('m_feedmatch').checked=false;
 $('m_settle').value=m.settlement_source_hint||'Unverified — review Kalshi contract';
 const title=`MARKET: ${m.ticker}\nStatus: ${m.status}\nStrike: ${m.strike_type||'?'} ${m.floor_strike??'none'}\nExchange close: ${m.close_time||'?'}\nExpiration: ${m.expiration_time||'?'}\nPrimary rule: ${m.rules_primary||'Not returned'}`;
 el.textContent=title+(paired?'\n\nPAIRED AVERAGES: This is a comparison of two 60-second CF Benchmarks index averages. The target is not a fixed strike. The opening average must come from the actual reference index. The target has been left blank; Coinbase spot is NOT a substitute. The form derives a provisional 15-minute start/cutoff from exchange close; review the exact rule times. Live price-direction outlook remains available, but an official Kalshi YES/NO call will say WAIT until the averaging model and reference data exist.':'\n\nPlease review comparison, settlement source and observation/cutoff before confirming.');
 }catch(e){el.textContent=`Lookup failed: ${e.message}`;}}
async function discoverKalshi(){const el=$('lookupResult');el.hidden=false;el.textContent='Searching public Kalshi series…';try{const r=await get('/api/kalshi/discover');const items=r.candidates||[];
 el.innerHTML=items.length?`Candidate markets (not verified settlement models):\n${items.slice(0,14).map(x=>`<button type="button" class="outline small candidate" data-ticker="${esc(x.ticker)}">${esc(x.asset)} · ${esc(x.title||x.ticker)}</button>`).join(' ')}`:'No verified 15-minute candidates found. Use the exact ticker or enter the target manually.';
 el.querySelectorAll('button.candidate').forEach(b=>b.onclick=()=>{const chosen=items.find(x=>x.ticker===b.dataset.ticker);selected=chosen?.asset||selected;discoveredSeries=chosen?.series_ticker||null;$('m_asset').value=selected;lookUpKalshi(b.dataset.ticker);});
 }catch(e){el.textContent='Automatic discovery unavailable. Manual market entry and direct ticker lookup are still supported.';}}
async function saveMarket(ev){ev.preventDefault();const v=id=>$(id).value.trim();$('formMessage').textContent='';try{
 const start=new Date(v('m_start')),cutoff=new Date(v('m_cutoff'));
 if(!Number.isFinite(+start)||!Number.isFinite(+cutoff)||cutoff<=start)
   throw new Error('Observation/cutoff must be later than market start. Check the imported contract times.');
 if(v('m_method')!=='paired_averages'&&!v('m_target'))
   throw new Error('A fixed-strike contract needs its real market reference target.');
 if(v('m_method')==='paired_averages'&&!v('m_ticker'))
   throw new Error('A relative opening/closing-average market requires its exact Kalshi ticker.');
 const m={asset:v('m_asset'),title:v('m_title'),target:v('m_target')||null,start_at:start.toISOString(),
 cutoff_at:cutoff.toISOString(),trading_close_at:v('m_tradeclose')?new Date(v('m_tradeclose')).toISOString():null,comparator:v('m_comp'),settlement_method:v('m_method'),
 averaging_start_at:v('m_method')==='average'?new Date(v('m_avg')).toISOString():null,
 settlement_source:v('m_settle'),market_ticker:v('m_ticker')||null,market_url:v('m_url')||null,
 yes_ask:v('m_yesask')||null,no_ask:v('m_noask')||null,
 rules:v('m_rules'),source:sourceForForm,verified_rules:$('m_verified').checked,reference_feed_matches_chart:$('m_feedmatch').checked,
 series_ticker:discoveredSeries,auto_follow:$('m_auto').checked};
 await send('/api/market','POST',m);selected=m.asset;closeMarket();notify('Market context saved. Settlement limitations remain visible.');processState(await get('/api/state'));loadChart(true);
 }catch(e){$('formMessage').textContent='Cannot save: '+e.message;}}
async function removeMarket(){try{await send('/api/market/'+$('m_asset').value,'DELETE');closeMarket();notify('Target removed. Outcome signals now WAIT.');processState(await get('/api/state'));loadChart(true);}catch(e){$('formMessage').textContent=e.message;}}
async function refreshHistory(){try{const r=await get('/api/predictions?limit=100');latestRecords=r.predictions;renderHistory();updateMarkers();if(!$('evaluationContent').hidden)loadEvaluation();}catch(e){console.warn(e.message);}}
function renderHistory(){const all=latestRecords;
 if(!all.length){$('historyContent').innerHTML='<div class="no-history">No real prediction snapshots recorded yet. Configure a target and run in LIVE mode to build an auditable sample.</div>';return;}
 $('historyContent').innerHTML=`<table class="history-table"><thead><tr><th>TIME</th><th>ASSET</th><th>MARKET</th><th>TARGET</th><th>CALL</th><th>OUTCOME</th><th>EVIDENCE</th><th>LEAD TIME</th><th>RESULT SOURCE</th></tr></thead><tbody>${all.map(r=>`<tr><td>${esc(new Date(r.timestamp).toLocaleString())}</td><td><strong>${esc(r.asset)}</strong></td><td>${esc(r.market_ticker||'Manual context')}</td><td>${money(r.target,r.asset)}</td><td><span class="signal-pill ${signalClass(r.action)}">${esc(r.action)}</span></td><td>${esc(r.preference)}</td><td>${r.strength}/100</td><td>${seconds(r.seconds_left)}</td><td>${esc(r.outcome===null?'Pending':r.outcome+' / '+r.outcome_source)}</td></tr>`).join('')}</tbody></table>`;}
function updateMarkers(){if(fallback){drawFallback();return;}if(!chart||!candleSeries||!window.LightweightCharts?.createSeriesMarkers)return;
 const matches=latestRecords.filter(x=>x.asset===selected&&x.action!=='WAIT').slice(-60).sort((a,b)=>Date.parse(a.timestamp)-Date.parse(b.timestamp));
 const markers=matches.map(r=>({time:Math.floor(Date.parse(r.timestamp)/1000/interval)*interval,position:r.action==='UP'?'belowBar':'aboveBar',color:r.action==='UP'?'#42e7b6':'#ff7b8e',shape:r.action==='UP'?'arrowUp':'arrowDown',text:r.action}));
 if(!markerPlugin)markerPlugin=window.LightweightCharts.createSeriesMarkers(candleSeries,markers);else markerPlugin.setMarkers(markers);
}
async function loadEvaluation(){try{const e=await get('/api/evaluation');const fmt=v=>v===null?'—':(100*v).toFixed(1)+'%';
 $('evaluationContent').innerHTML=`<div class="evaluation-grid"><div class="eval-stat"><small>LIVE PREDICTIONS RECORDED</small><strong>${e.total_predictions}</strong></div><div class="eval-stat"><small>OFFICIALLY RESOLVED WINDOWS</small><strong>${e.official_evaluated_windows}</strong></div><div class="eval-stat"><small>DIRECTIONAL COVERAGE</small><strong>${fmt(e.coverage)}</strong></div><div class="eval-stat"><small>OFFICIAL-SAMPLE ACCURACY</small><strong>${fmt(e.accuracy)}</strong></div><div class="eval-stat"><small>BASELINE ACCURACY</small><strong>${fmt(e.baseline_accuracy)}</strong></div><div class="eval-stat"><small>LEAD-TIME SAMPLES</small><strong>${e.evaluated_lead_samples}</strong></div><div class="eval-stat"><small>DIRECTIONAL CALLS</small><strong>${e.directional_calls}</strong></div><div class="eval-stat"><small>RECORDED WAIT SNAPSHOTS</small><strong>${e.wait_recordings}</strong></div></div><div class="eval-note">${esc(e.sampling)}<br><br>${e.official_evaluated_windows===0?'No officially settled market windows are available yet. Accuracy is deliberately unreported.':'Accuracy is based on recorded official-settlement outcomes and is not a profitability estimate.'}<br><br>${ASSETS.map(a=>`${a}: ${e.by_asset[a].n} evaluated directional samples, accuracy ${fmt(e.by_asset[a].accuracy)}`).join(' · ')}
 <br><br><strong>Lead time:</strong> ${[60,300,600].map(h=>`${h===60?'1m':h===300?'5m':'10m'}: ${e.by_horizon[h]?.n||0} calls / ${fmt(e.by_horizon[h]?.accuracy)}`).join(' · ')}
 <br><strong>Evidence buckets:</strong> ${Object.entries(e.by_evidence_bucket||{}).map(([k,v])=>`${k}: ${v.n} / ${fmt(v.accuracy)}`).join(' · ')}<br><strong>WAIT share of recorded snapshots:</strong> ${fmt(e.wait_percentage)}
 </div>`;
 }catch(x){$('evaluationContent').textContent='Evaluation unavailable: '+x.message;}}
async function loadSettings(){try{const s=await get('/api/settings');$('s_threshold').value=s.min_evidence;$('thresholdText').textContent=s.min_evidence;$('s_time').value=s.min_seconds_left;$('s_stale').value=s.stale_seconds;$('s_sound').checked=alertSound;$('s_quiet').checked=alertQuiet;$('s_cooldown').value=alertCooldown;ASSETS.forEach(a=>$('s_'+a.toLowerCase()).checked=allowedAlerts[a]);}catch(e){notify('Settings unavailable');}}
function wireEvents(){
 document.querySelector('.learn-audit').addEventListener('toggle',ev=>{if(ev.target.open)loadLearningHistory();});
 $('scalpTrackForm').onsubmit=trackScalpEntry;$('scalpUseAsk').onclick=useCurrentScalpAsk;
 $('editMarket').onclick=openMarket;$('closeModal').onclick=closeMarket;$('cancelMarket').onclick=closeMarket;$('modalBackdrop').onclick=e=>{if(e.target===$('modalBackdrop'))closeMarket();};
 $('lookupButton').onclick=()=>{$('lookupTicker').value?lookUpKalshi($('lookupTicker').value.trim()):notify('Paste the market ticker first.');};
 $('discoverButton').onclick=discoverKalshi;$('marketForm').onsubmit=saveMarket;$('deleteMarket').onclick=removeMarket;
 $('m_method').onchange=()=>{$('avgGroup').hidden=$('m_method').value!=='average';};
 $('settingsToggle').onclick=()=>{$('settingsBackdrop').hidden=false;loadSettings();};
 $('settingsClose').onclick=()=>{$('settingsBackdrop').hidden=true;};$('settingsBackdrop').onclick=e=>{if(e.target===$('settingsBackdrop'))$('settingsBackdrop').hidden=true;};
 $('s_threshold').oninput=()=>{$('thresholdText').textContent=$('s_threshold').value;};
 $('settingsForm').onsubmit=async e=>{e.preventDefault();try{await send('/api/settings','POST',{min_evidence:Number($('s_threshold').value),min_seconds_left:Number($('s_time').value),stale_seconds:Number($('s_stale').value)});alertSound=$('s_sound').checked;alertQuiet=$('s_quiet').checked;alertCooldown=Number($('s_cooldown').value);localStorage.setItem('quarter_sound',alertSound?'on':'off');localStorage.setItem('quarter_quiet',alertQuiet?'on':'off');localStorage.setItem('quarter_cooldown',String(alertCooldown));ASSETS.forEach(a=>{allowedAlerts[a]=$('s_'+a.toLowerCase()).checked;localStorage.setItem('quarter_alert_'+a,allowedAlerts[a]?'on':'off');});$('settingsBackdrop').hidden=true;notify('Settings saved.');}catch(err){notify(err.message);}};
 document.querySelectorAll('#intervals button').forEach(b=>b.onclick=()=>{interval=+b.dataset.int;historical=[];document.querySelectorAll('#intervals button').forEach(x=>x.classList.toggle('selected',x===b));loadChart(true);});
 $('historyTab').onclick=()=>{ $('historyContent').hidden=false;$('evaluationContent').hidden=true;$('historyTab').classList.add('active');$('evaluationTab').classList.remove('active');};
 $('evaluationTab').onclick=()=>{ $('historyContent').hidden=true;$('evaluationContent').hidden=false;$('evaluationTab').classList.add('active');$('historyTab').classList.remove('active');loadEvaluation();};
 $('refreshHistory').onclick=refreshHistory;
 const btn=$('alertToggle');btn.textContent=alertEnabled?'🔔 Alerts on':'🔕 Alerts off';btn.onclick=async()=>{alertEnabled=!alertEnabled;localStorage.setItem('quarter_alerts',alertEnabled?'on':'off');btn.textContent=alertEnabled?'🔔 Alerts on':'🔕 Alerts off';
  if(alertEnabled&&state)ASSETS.forEach(a=>lastSignal[a]=state.assets[a].action);
  if(alertEnabled&&'Notification'in window&&Notification.permission==='default')await Notification.requestPermission();notify(alertEnabled?'Alerts on — changes only, with cooldown':'Alerts off');};
 document.addEventListener('keydown',e=>{if(e.key==='Escape'){closeMarket();$('settingsBackdrop').hidden=true;}});
}
async function start(){wireEvents();connect();setInterval(()=>{$('clock').textContent=new Date().toLocaleTimeString();if(state){const passed=(Date.now()-Date.parse(state.timestamp))/1000;document.querySelectorAll('.asset-card').forEach(el=>{const s=state.assets[el.dataset.asset];const count=el.querySelector('.card-bottom .card-stat div');if(count&&s.seconds_left!==null)count.textContent=seconds(s.seconds_left-passed)+' left';});}},1000);
 setTimeout(async()=>{if(awaitingFirstData){try{processState(await get('/api/state'));}catch(e){console.error(e.message);}}},1800);
}
start();
