"use strict";
const $ = id => document.getElementById(id);
const compact = location.pathname === "/widget";
let ko = new URLSearchParams(location.search).get("lang") === "ko";
const word = (en, kr) => ko ? kr : en;
let current, lost=false, signature="";
document.body.classList.toggle("compact",compact);
function node(tag, cls, value){
  const el=document.createElement(tag);
  if(cls) el.className=cls;
  if(value!==undefined) el.textContent=value;
  return el;
}
function avatar(kind){
  const box=node("span","avatar");
  const ns="http://www.w3.org/2000/svg", svg=document.createElementNS(ns,"svg");
  const path=document.createElementNS(ns,"path");
  path.setAttribute("d",kind==="codex"?"M4 6l6 6-6 6M13 18h7":"M3 18 10 5a2 2 0 0 1 4 0l7 13M7 12q5 6 10 0");
  svg.setAttribute("viewBox","0 0 24 24");
  svg.setAttribute("aria-hidden","true");
  svg.append(path);box.append(svg);
  return box;
}
function localize(){
  document.documentElement.lang=ko?"ko":"en";
  document.title=word("Quota left","잔여 한도")+" · Foundry";
  $("demo").textContent=word("Demo","데모");
  $("kicker").textContent=word("Account overview","계정별 사용 현황");
  $("heading").textContent=word(compact?"Quota left":"Remaining quota","남은 한도");
  $("language").textContent=word("한국어","EN");
  $("language").setAttribute("aria-label",word("한국어로 전환","Switch to English"));
  $("change").href=(compact?"/":"/widget")+"?lang="+(ko?"ko":"en");
  const toggle=compact?word("Dashboard","대시보드"):word("Compact view","위젯 보기");
  $("change").title=toggle;
  $("view").textContent=toggle;
  $("change").setAttribute("aria-label",toggle);
  $("scope").textContent=word("Read-only · Local dashboard","로컬 대시보드 · 읽기 전용");
  $("help-title").textContent=word("How to read the numbers","잔량과 하루 기준 보는 법");
  $("help-text").textContent=word(
    "Bars show the remaining percentage in each reported window. Reset times use your local clock. Daily pace divides weekly percentage points left by days until reset, using at least one day. It is a guide, not a provider limit. The hourly trend appears after at least an hour with two decreases and no long gap or upward adjustment. No account is switched. Duplicate detection needs an identity from the CLI. History stays in memory.",
    "막대는 각 기간의 남은 비율입니다. 초기화 시각은 이 기기의 시간대 기준입니다. 하루 기준은 주간 잔량을 남은 일수로 나눈 참고치이며, 하루 미만이면 현재 잔량을 표시합니다. 한 시간 이상 연속으로 관측하고 잔량이 두 번 이상 줄어야 시간당 속도를 보여 줍니다. 잔량이 증가하거나 기록이 끊기면 다시 관측합니다. 계정 전환은 하지 않습니다. 공식 CLI에서 식별할 수 있는 계정만 중복을 표시합니다. 추이는 프로그램이 열린 동안만 유지됩니다.");
  signature="";
}
function pretty(pct){
  if(pct==null)return "—";
  if(pct>0 && pct<0.1)return "<0.1%";
  return Number(pct.toFixed(1))+"%";
}
function name(mins){
  if(mins===10080)return word("Weekly","주간");
  if(mins%1440===0)return mins/1440+word(" days","일");
  if(mins%60===0)return mins/60+word(" hours","시간");
  return mins+word(" min","분");
}
function resetAt(seconds){
  const val=node("time");
  if(!seconds){val.textContent="—";return val;}
  const date=new Date(seconds*1000);
  val.dateTime=date.toISOString();
  val.textContent=date.toLocaleString(ko?"ko-KR":"en-GB",{month:compact?"numeric":"short",day:"numeric",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
  val.title=date.toLocaleString(ko?"ko-KR":"en-GB",{dateStyle:"full",timeStyle:"long"});
  return val;
}
function explain(p){
  const pair={
    duplicate:["Same account as "+p.same_as,p.same_as+"와 같은 계정입니다."],
    missing:["CLI unavailable. Check the executable or WSL profile.","CLI 경로나 WSL 설정을 확인해 주세요."],
    login:["Sign in using the official CLI.","공식 CLI에서 로그인해 주세요."],
    timeout:["Query timed out. Waiting for the next reading.","응답 시간이 초과됐습니다. 다음 조회를 기다립니다."],
    changed:["The account changed during the query. Waiting for a stable reading.","조회 중 계정이 바뀌었습니다. 다음 조회를 기다립니다."],
    empty:["No supported usage window reported.","확인 가능한 잔량 데이터가 없습니다."],
    expired:["Reset reached. Waiting for the next reading.","초기화 시각이 지났습니다. 새 잔량을 기다립니다."],
    offline:["Usage is temporarily unavailable.","일시적으로 잔량을 가져올 수 없습니다."]
  };
  return word(...(pair[p.status]||pair.offline));
}
function card(profile,group,now,stale){
  const a=node("article",profile.kind);
  const meta=node("div","meta"), profileBox=node("div","profile");
  const headline=node("h2","",profile.label);
  if(group && profile.kind==="agy"){
    headline.append(node("span","group",group.family));
    if(!compact) headline.lastChild.classList.add("block");
  }
  profileBox.append(avatar(profile.kind),headline);
  meta.append(profileBox,node("span","source",profile.kind==="agy"?"ANTIGRAVITY":"CODEX"));
  a.append(meta);
  if(profile.status!=="ok"||!group){
    a.append(node("div","notice",explain(profile)));
    return a;
  }
  const list=node("div","windows");
  let weekly;
  for(const w of group.windows){
    const left=stale||w.expired||(w.reset&&w.reset<=now)?null:w.left;
    const t=node("div",left!==null && left<20?"low":"");
    const nums=node("div","numbers");
    nums.append(node("span","number-label",name(w.minutes)),node("strong","",pretty(left)));
    const bar=node("progress");
    bar.max=100;bar.value=left??0;
    bar.setAttribute("aria-label",name(w.minutes)+" "+pretty(left));
    const reset=node("div","reset");
    reset.append(node("span","",word("Resets","초기화")),resetAt(w.reset));
    t.append(nums,bar,reset);
    list.append(t);
    if(w.minutes===10080 && left!=null)weekly=w;
  }
  a.append(list);
  const pace=node("div","pace");
  if(weekly && weekly.per_day!=null){
    pace.append(node("span","",word("Daily pace","하루 기준")));
    if(weekly.hourly!=null){
      pace.append(node("span",weekly.at_risk?"risk":"",weekly.hourly+word(" pp/h"," %p/시간")));
    }
    pace.append(node("b","",weekly.per_day+word(" pp/day"," %p/일")));
  }else{
    pace.append(node("span","",word("Daily pace unavailable","하루 기준을 계산할 수 없습니다.")));
  }
  a.append(pace);
  return a;
}
function draw(){
  const now=Math.floor(Date.now()/1000);
  const stale=lost||!current||now-current.updated>current.interval+60;
  $("empty").hidden=!stale;
  $("empty").textContent=word("Reading unavailable. Percentages are hidden until the next update.","연결을 확인하고 있습니다. 새로 조회할 때까지 잔량을 숨깁니다.");
  if(!current)return;
  $("demo").hidden=!current.demo;
  $("connection").textContent=stale?word("Offline","연결 대기"):current.connected+"/"+current.total+word(" connected","개 연결");
  $("connection").classList.toggle("alert",stale||current.connected!==current.total);
  const stamp=new Date(current.updated*1000).toLocaleTimeString(ko?"ko-KR":"en-GB",{hourCycle:"h23"});
  $("time").textContent=word("Updated ","최근 조회 ")+stamp+"   ·   "+word("Every ","")+current.interval+word("s","초 간격");
  const expired=current.profiles.flatMap(p=>p.groups.flatMap(g=>g.windows.map(w=>Boolean(w.reset&&w.reset<=now))));
  const next=[current.updated,stale,...expired].join();
  if(next===signature)return;
  signature=next;
  const cards=[];
  for(const p of current.profiles){
    if(p.status==="ok")for(const g of p.groups) cards.push(card(p,g,now,stale));
    else cards.push(card(p,null,now,stale));
  }
  $("cards").replaceChildren(...cards);
}
async function read(){
  try{
    const r=await fetch("/api/usage",{cache:"no-store",signal:AbortSignal.timeout(6000)});
    if(!r.ok)throw Error();
    current=await r.json();lost=false;
  }catch{lost=true;}
  draw();
  setTimeout(read,Math.min(10000,(current?.interval||10)*500));
}
$("language").onclick=()=>{
  ko=!ko;
  history.replaceState(null,"",location.pathname+"?lang="+(ko?"ko":"en"));
  localize();draw();
};
localize();
read();
setInterval(draw,5000);
