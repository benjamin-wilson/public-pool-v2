// Deterministic, entirely local inputs for dashboard rendering and failure tests.
import {Dashboard} from '../dashboard/reader.mjs';
import {ranges} from '../dashboard/regions.mjs';

export const login = 'mipcBbFg9gMiCh81Kj8tqqdgoZub1ZJRfn';
export const sites = ['us-01','de-01'].map((site_id,i) => ({
  site_id,label:i?'EU':'US', network:'mainnet',token:(i?'e':'a').repeat(64),
}));
const asHash = n => n.toString(16).padStart(64,'0');
const tip = asHash(5269);

export function sample(site, end, boot = 0) {
  const eu = site.site_id === 'de-01';
  const accepted = (eu?970050:1680942)+Math.max(0,end-1800000000)*60;
  return {schema_version:1,scope:'local-solo',site_id:site.site_id,network:'mainnet',fee_bps:0,
    boot_id:asHash(boot+1).slice(-16),started_at:boot || 1000,observed_at:end+1,sample_end:end,
    stats_ok:true,online:true,local_ok:true,storage_ok:true,job_height:961224,prevhash:tip,
    best:eu?38570000000000:21602000000000,
    connected:eu?24222:38564,active_workers:eu?9224:15007,active_worker_window_seconds:300,
    run_totals:{accepted:String(accepted)},
    windows:[60,300+end%60].map(seconds => ({seconds,accepted:seconds*(eu?289:497),
      credited_micro:String(BigInt(eu?18:32)*10n**21n*BigInt(seconds)/2n**32n),complete:!boot}))};
}

function series(site,range,now) {
  const eu = site.label === 'EU';
  const [span,duration] = ranges.get(range);
  const start = (Math.floor(now/span)+1)*span-duration;
  const points = [];
  const n = duration/span;
  for (let i=0; i<n; i++) {
    const v = i/n;
    const phase = eu ? 2 : 0.15;
    const rate = (eu ? 17.6 : 31.5) + Math.sin(v*13+phase)*2.7 +
      Math.sin(v*38+phase)*1.1 + Math.sin(i*14.81+phase)*0.9 + Math.cos(i*11.31)*0.45 +
      (eu ? -0.8 : 1.7) * Math.cos(v*21);
    points.push([start+span*i,rate*1e15,Math.round(rate*span*11)]);
  }
  return {start,span,duration,points,best:sample(site,now).best};
}

export function fixture() {
  const state = {now: Math.floor(Date.now()/5e3)*5+2,offline:new Set(),calls:[]};
  const fetch = async (site,path) => {
    state.calls.push([site.site_id,path]);
    if (state.offline.has(site.site_id)) throw new Error('fixture unavailable');
    const eu = site.label === 'EU';
    const end = Math.floor((state.now-1)/5)*5;
    const record = sample(site,end);
    if (path === 'federation') return record;
    if (path === 'network') return {height:961224,prevhash:tip,difficulty:135073190226893,
      difficulty_micro:'135073190226893000000',reward:314278490,transactions:3242};
    if (path === 'federation/scores') return {...record,rows:Array.from({length:6},(_,i) => ({
      identity:asHash(i===0?1:(eu?100:10)+i),digest:asHash((65535n<<208n)*BigInt(i+1)/BigInt(record.best)),
      best:record.best/(i+1),difficulty_micro:String(BigInt(record.best)*1000000n/BigInt(i+1)),
      device:['Bitaxe','Antminer','Avalon','Braiins','NerdQAxe','WhatsMiner'][i],at:state.now-21000*(i+1)}))};
    if (path === 'blocks') return [{hash:asHash(eu?53:54),height:eu?960919:961215,
      address:login,worker:eu?'west-roof':'workshop',at:state.now-(eu?182800:5423),reward:313990320,status:'accepted'}];
    if (path.startsWith('hashrate?')) return series(site,path.split('=')[1],state.now);
    if (path.startsWith('miners/'+login)) {
      const [, query] = path.split('?');
      const range = new URLSearchParams(query).get('range');
      const name = 'workshop';
      const rate = eu ? 1800000000000 : 3200000000000;
      if (path.includes('/hashrate?')) {
        const data = series(site,range,state.now);
        for (const p of data.points) { p[1] /= 1e4; p[2] = Math.floor(p[2]/1000); }
        return data;
      }
      if (path.includes('/history?')) {
        const {span,duration,start} = series(site,range,state.now);
        return {span,duration,start,offset:0,more:false,workers:[{worker:name,accepted:256,credited_micro:'51200000000000',
          best:record.best,last_bucket:start+duration-span}]};
      }
      const summary = {accepted:114,rejected:1,stale:0,best:record.best,hashrate:rate};
      return {...summary,address:login,connected:1,active_workers:1,active_worker_window_seconds:300,
        workers:[{...summary,worker:name,session:'1',agent:'Bitaxe',tls:false,protocol:'v1',
          connected_at:state.now-1800,active:true,last_credited_share:state.now-8,
          difficulty:200000,difficulty_micro:'200000000000',last_share:state.now-8}]};
    }
    throw new Error('Unexpected fixture path');
  };
  state.reader = new Dashboard(sites,{stratum_endpoint:'solo.example.org:3333',stratum_port:3333,
    backup_endpoint:'backup-solo.example.org:3333',backup_port:3333},fetch,()=>state.now);
  state.refresh = async () => {
    await state.reader.sample();
    await state.reader.history();
  };
  return state;
}
