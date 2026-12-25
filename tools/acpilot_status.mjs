// Offline only. Node 24+ with native Zstandard. No packages, uploads or device access.
// node tools/acpilot_status.mjs --test
// node tools/acpilot_status.mjs path/to/*qlog.zst
// Pass one route at a time in segment order. Each output line stands alone.
import {readFileSync} from 'node:fs'
import {zstdDecompressSync} from 'node:zlib'

// Fixed cereal/log.capnp layout on bfcd2ec and d713572. Reject unfamiliar framing.
// [service, nominal Hz, qlog divisor]. null means absent from ordinary qlogs.
const topics = {
  5:['can',100,2053], 13:['radarState',20,5], 19:['liveCalibration',4,4],
  22:['carState',100,10], 24:['longitudinalPlan',20,10], 63:['cameraOdometry',20,10],
  75:['modelV2',20,null], 94:['liveTorqueParameters',4,1], 129:['livePose',20,4],
  130:['selfdriveState',100,10], 131:['liveTracks',20,null], 146:['liveDelay',4,1],
  151:['driverMonitoringState',20,10]
}
const alerts = ['commIssue/', 'commIssueAvgFreq/', 'selfdrivedLagging/', 'canError/', 'processNotRunning/']
const check = ok => { if (!ok) throw Error('unsupported or incomplete log') }
function ascii(bytes) {
  let s = ''
  for (let i=0; i<bytes.length; i+=4096) s += String.fromCharCode(...bytes.subarray(i,i+4096))
  return s
}
function* events(bytes) {
  const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  const u32 = p => v.getUint32(p,true)
  let pos = 0
  while (pos < bytes.length) {
    check(pos+8 <= bytes.length)
    const n = u32(pos)+1
    check(n<=512 && pos+4+4*n<=bytes.length)
    const base = pos+8*(1+Math.floor(n/2))
    let end = base
    for (let i=0; i<n; i++) end += u32(pos+4+i*4)*8
    check(end<=bytes.length && u32(pos+4)>=4 && u32(base)===0 && u32(base+4)===65538)
    const tag = v.getUint16(base+16,true)
    const id = tag+1+Number(tag>=66)
    const t = Number(v.getBigUint64(base+8,true))/1e9
    const valid = !(bytes[base+18]&1)
    // Only inspect simple inline struct payloads. Skip far pointers explicitly.
    const ptr = u32(base+24), start = base+32+(v.getInt32(base+24,true)>>2)*8
    const len = v.getUint16(base+28,true)*8
    const data = (ptr&3)===0 && start>=base+32 && start+len<=base+8*u32(pos+4) && len>=8
      ? bytes.subarray(start,start+len) : null
    yield {id,t,valid,data,raw:bytes.subarray(pos,end)}
    pos = end
  }
}
function analyze(bytes, quick) {
  const streams = {}, times = {}, warnings = {}, builds = new Set()
  let active=0, enabled=0, decoded=0, calibratedInvalid=0, calibrationDecoded=0, nack=0, ending=false
  for (const [name,hz,div] of Object.values(topics)) {
    streams[name] = {expectedHz:quick ? (div ? hz/div : null) : hz, samples:0, invalid:0}
    times[name] = []
  }
  for (const {id,t,valid,data,raw} of events(bytes)) {
    if (id===1) {
      const init = ascii(raw)
      for (const hash of ['bfcd2ec602a6d97a532ade0d3c844ff18ba61944','d7135725877e0ef25cdfb48458a3f9c735d3deb8']) {
        if (init.includes(hash)) builds.add(hash.slice(0,7))
      }
    }
    if (id===73 && data && data[0]<=1 && data[1]===0) ending=true
    if ((id===18 || id===85) && ascii(raw).includes('SPI got NACK')) nack++
    if (!topics[id]) continue
    const name=topics[id][0], s=streams[name]
    times[name].push(t)
    s.samples++
    if (!valid) s.invalid++
    if (id===19 && data) {
      calibrationDecoded++
      if (!valid && data[1]===100 && data[2]===1 && !data[3]) calibratedInvalid++
    }
    if (id===130) {
      if (valid && data) {
        decoded++
        if (data[2]&1) enabled++
        if (data[2]&2) active++
      }
      const text = ascii(raw)
      for (const key of alerts) if (text.includes(key)) warnings[key] = (warnings[key]||0)+1
    }
  }
  for (const [name,s] of Object.entries(streams)) {
    const ts=times[name].sort((a,b)=>a-b)
    const span=ts.at(-1)-ts[0]
    if (span>0) {
      s.recordedHz=+((ts.length-1)/span).toFixed(3)
      let gap=0
      for (let i=1;i<ts.length;i++) gap=Math.max(gap,ts[i]-ts[i-1])
      s.maxGapMs=Math.round(gap*1000)
    }
  }
  check(ending && streams.carState.samples>0)
  return {kind:quick?'qlog':'rlog',initHashMatches:[...builds],streams,warningSamples:warnings,
    validStateSamplesDecoded:decoded,enabledSamples:enabled,activeSamples:active,
    calibrationDecoded,calibratedInvalid,nackLogMessages:nack}
}

function test() {
  const packet=(id,ms,flag=0,invalid=false)=>{
    const b=new Uint8Array(48), v=new DataView(b.buffer)
    v.setUint32(4,5,true)
    v.setUint32(12,65538,true)
    v.setBigUint64(16,BigInt(ms)*1000000n,true)
    v.setUint16(24,id-1-Number(id>67),true)
    b[26]=Number(invalid)
    b[36]=1
    b[42]=flag
    return b
  }
  const cal=packet(19,130,1,true)
  cal[41]=100
  const log=Uint8Array.of(...packet(22,100),...packet(22,200,0,true),...cal,...packet(130,160,3),...packet(73,201))
  const q=analyze(log,true), r=analyze(log,false)
  check(q.streams.carState.recordedHz===10 && q.streams.carState.invalid===1)
  check(q.streams.carState.maxGapMs===100 && q.streams.carState.expectedHz===10)
  check(r.streams.carState.expectedHz===100 && q.streams.modelV2.expectedHz===null)
  check(q.enabledSamples===1 && q.activeSamples===1 && q.calibratedInvalid===1)
  for (const bad of [log.slice(0,-1),log.slice(0,-48),new Uint8Array(),Uint8Array.of(255,255,255,255,0,0,0,0)]) {
    let rejected=false
    try { analyze(bad,true) } catch { rejected=true }
    check(rejected)
  }
  return 'Synthetic checks passed'
}

const args=process.argv.slice(2)
if (args.length===1 && args[0]==='--test') console.log(test())
else if (!args.length) throw Error('Supply local qlog.zst or rlog.zst paths')
else for (const [index,path] of args.entries()) {
  try {
    const kind=path.match(/([qr])log(?: \(\d+\))?\.zst$/i)
    check(kind)
    const bytes=zstdDecompressSync(readFileSync(path),{maxOutputLength:512*1024*1024})
    console.log(JSON.stringify({index,...analyze(bytes,kind[1].toLowerCase()==='q')}))
  } catch {
    console.log(JSON.stringify({index,error:'Unreadable, incomplete or unsupported segment. Excluded.'}))
    process.exitCode=1
  }
}
