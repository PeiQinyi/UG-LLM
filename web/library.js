"use strict";
const $ = id => document.getElementById(id);
const labels = {clear:"未发现重复",kept:"人工保留",partial:"部分重复",pending:"正在查重",limited:"依据不足",
  duplicate:"重复",review:"待人工审核",unavailable:"无法读取"};
const jobs = {hold:"暂未入库",excluded:"已排除",ready:"待提取",done:"已提取",queued:"等待入库",
  working:"正在准备视频",error:"入库失败",stale:"版本待核对",missing:"文件缺失",running:"正在提取"};
const filters = {all:"全部视频",valid:"有效视频",review:"待审核",low:"清晰度提醒",ready:"待提取",done:"已提取",excluded:"已排除",error:"需处理",working:"正在入库",running:"正在提取",deleted:"回收站"};
let data={items:[]}, page=1, last="", updating=false, saving=false;
let focusId = Number(new URLSearchParams(location.search).get("id"));
const selected=new Set();
function node(tag,text,cls) {
  const e=document.createElement(tag);
  if (text!=null) e.textContent=text;
  if(cls) e.className=cls;
  return e;
}
function button(label,action) {
  const b=node("button",label);
  b.onclick=action;
  return b;
}
function link(label,url) {
  const a=node("a",label);
  a.href=url;
  return a;
}
function msg(text,bad=false) {
  $("status").textContent=text;
  $("status").classList.toggle("bad",bad);
}
function time(s) {
  s=Math.floor(s);
  return Math.floor(s/60)+":"+String(s%60).padStart(2,"0");
}
function matches(r,key) {
  if(r.state==="deleted")return key==="deleted";
  switch(key) {
    case "all":return true;
    case "valid":return r.eligible;
    case "review":return r.state==="review";
    case "low":return r.low;
    case "working":return ["queued","working"].includes(r.job);
    case "error":return !!r.error || ["unavailable","limited"].includes(r.state);
    default:return r.job===key;
  }
}
function updateRun(){
  $("run").hidden=!data.canRun;
  $("run").disabled=!selected.size || saving;
  $("run").textContent="送入提取 ("+selected.size+")";
}
function row(r) {
  const card=node("article"), info=node("div"), identity=node("div",null,"identity");
  if(data.canRun && r.job==="ready") {
    const box=node("input");
    box.type="checkbox"; box.checked=selected.has(r.code);
    box.setAttribute("aria-label","选中 "+r.code);
    box.onchange=()=>{ if(box.checked) selected.add(r.code); else selected.delete(r.code); updateRun(); };
    identity.append(box);
  }
  identity.append(node("strong",r.code));
  if(r.seconds) identity.append(node("small",time(r.seconds)));
  const upload=r.url.startsWith("上传文件/");
  const a=upload?node("span",r.url.split("/").at(-1)):link(r.url.replace(/^https?:\/\/(www\.)?/,""),r.url);
  a.title=r.url; a.className="source";
  if(!upload){a.target="_blank";a.rel="noopener noreferrer";}
  info.append(identity,a);
  if(r.title)info.insertBefore(node("div",r.title,"video-title"),a);
  if(r.state==="deleted"){
    card.append(info,node("div",""),node("span","已删除","tag"),button("恢复",()=>save({action:"restore",code:r.code})));
    return card;
  }
  const quality=node("div");
  quality.append(node("span",r.height?r.width+" × "+r.height:"分辨率待测"));
  if(r.height && r.height<720)quality.append(node("small","低于 720P","warn"));
  if(r.flagged)quality.append(node("small","已标记不清晰","warn"));
  const state=node("div");
  state.append(node("span",r.job==="hold"?(r.state==="pending" && r.detail?.startsWith("首条")?"准备入库":labels[r.state]):jobs[r.job],"tag "+r.job));
  if(r.state==="pending" && r.detail)state.append(node("small",r.detail));
  if(r.job!=="hold" && r.job!=="excluded")state.append(node("small",labels[r.state]));
  if(r.original)state.append(node("small","关联 "+r.original));
  if(r.intervals.length)state.append(node("small","重复区间 "+r.intervals.map(x=>x.map(time).join("–")).join("、")));
  if(r.error || r.state==="unavailable")state.append(node("small",r.error||r.detail,"warn"));
  const actions=node("div",null,"actions");
  if(["ready","done","running","stale"].includes(r.job))actions.append(button("播放",()=>{
    $("caption").textContent=r.code+" · "+r.width+" × "+r.height;
    $("video").src="/api/library/"+r.code+".mp4";$("player").showModal();
  }));
  if(r.state==="duplicate"){
    actions.append(button("仍然入库",()=>{
      if(confirm("保留 "+r.code+" 和原视频两条记录？系统会准备完整视频，完成后可在处理管线中查看。"))
        save({action:"include",code:r.code});
    }));
    if(r.detail)state.append(node("small",r.detail));
  }
  if(r.state==="duplicate" && [1,3].includes(r.quick)){
    actions.append(button("精细复查",()=>save({action:"verify",code:r.code})));
  }else if(r.original && !["pending","unavailable"].includes(r.state))actions.append(link(r.state==="review"?"对比审核":"审核记录","/review?id="+r.id));
  if(data.reviewOnline && ["ready","done","running"].includes(r.job))
    actions.append(link("处理管线","http://127.0.0.1:8765/?id="+r.code+"#jobs"));
  if(["clear","limited"].includes(r.state) && data.items.some(a=>a.eligible && a.id<r.id))actions.append(button("指定对比",()=>{
    $("selectedB").textContent="新提交的视频 B · "+r.code;
    $("reference").replaceChildren(...data.items.filter(a=>a.eligible && a.id<r.id).map(a=>{
      const option=node("option",a.code+" · "+a.url.split("/").at(-1).slice(0,48));
      option.value=a.code;
      return option;
    }));
    $("compare").onclick=()=>{$("pair").close();save({action:"compare",code:r.code,ref:$("reference").value});};
    $("pair").showModal();
  }));
  if(["missing","error"].includes(r.job))actions.append(button("重新入库",()=>save({action:"retry",code:r.code})));
  if(r.state==="unavailable")actions.append(link("补查","/#results"));
  if(r.job!=="excluded")actions.append(button(r.flagged?"取消标记":"标记不清晰",()=>save({action:"quality",code:r.code,flagged:!r.flagged})));
  const del=button("删除",()=>{
    if(confirm("将 "+r.code+" 移到回收站？它将从登记结果、查重和处理管线中移除。可在回收站恢复。"))
      save({action:"delete",code:r.code});
  });
  del.className="delete";actions.append(del);
  card.append(info,quality,state,actions);
  return card;
}
function render() {
  const key=$("filter").value, q=$("search").value.trim().toLowerCase();
  const rows=data.items.filter(r=>matches(r,key) && (r.code+" "+r.url+" "+(r.title||"")).toLowerCase().includes(q));
  $("summary").replaceChildren(...["all","valid","review","low","ready","excluded","deleted"].map(k=>{
    const b=button(filters[k],()=>{$("filter").value=k;page=1;render();});
    b.prepend(node("b",data.items.filter(r=>matches(r,k)).length));
    b.setAttribute("aria-pressed",String(key===k));
    return b;
  }));
  for(const code of selected)if(!data.items.some(r=>r.code===code && r.job==="ready"))selected.delete(code);
  updateRun();
  const pages=Math.max(1,Math.ceil(rows.length/20));
  page=Math.min(page,pages);
  $("upstream").hidden=!data.reviewOnline;
  msg("共 "+rows.length+" 条");
  $("list").replaceChildren(...rows.slice((page-1)*20,page*20).map(row));
  if(!rows.length)$("list").append(node("p","没有符合条件的视频。"));
  $("pages").hidden=pages===1;$("prev").disabled=page===1;$("next").disabled=page===pages;
  $("page").textContent=page+" / "+pages;
}
async function load(force=false){
  if(updating || saving)return;
  updating=true;
  try{
    const r=await fetch("/api/library",{cache:"no-store"});
    const body=await r.text(),parsed=JSON.parse(body);
    if(!r.ok)throw Error(parsed.error);
    if(last!==body||force){
      data=parsed;last=body;
      if(focusId){
        const item=data.items.find(r=>r.id===focusId);
        if(item){
          $("search").value=item.code;
          if(item.state!=="duplicate")$("filter").value="all";
        }
        focusId=0;
      }
      render();
    }
  }catch(e){msg(e.message||"读取失败，请刷新。",true);last="";}
  finally{updating=false;}
}
async function save(body){
  if(saving)return;
  saving=true;updateRun();
  try {
    const r=await fetch("/api/library",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const result=await r.json();
    if(!r.ok)throw Error(result.error);
    if(result.review){location.assign("/review?id="+result.review);return;}
    if(body.action==="run")selected.clear();
    if(["include","verify"].includes(body.action)){
      $("filter").value="all";page=1;
      $("search").value=body.code;
      if(location.hash==="#excluded")history.replaceState(null,"",location.pathname);
    }
    saving=false;
    await load(true);
    if(result.started)msg("已提交 "+result.started.length+" 条视频。");
    if(body.action==="delete")msg("已移入回收站，可从回收站恢复。");
    if(body.action==="restore")msg("已恢复到资源库。");
    if(body.action==="include")msg(body.code+" 已选择保留，完整视频准备好后即可提取。");
    if(body.action==="verify")msg(body.code+" 已安排全片复查。");
  }catch(e){msg(e.message||"操作失败，请刷新后重试。",true);}
  finally{saving=false;updateRun();}
}
for(const [key,label] of Object.entries(filters)){
  const option=node("option",label);option.value=key;$("filter").append(option);
}
if(location.hash==="#excluded")$("filter").value="excluded";
$("search").oninput=$("filter").onchange=()=>{page=1;render();};
$("prev").onclick=()=>{page--;render();};
$("next").onclick=()=>{page++;render();};
$("refresh").onclick=()=>load(true);
$("run").onclick=()=>{if(confirm("将选中的 "+selected.size+" 条视频发送到已配置的提取服务器？"))save({action:"run",codes:[...selected]});};
$("close").onclick=()=>$("player").close();
$("cancel").onclick=()=>$("pair").close();
$("player").onclose=()=>{$("video").pause();$("video").removeAttribute("src");$("video").load();};
load();
setInterval(()=>{if(!document.hidden)load();},4000);
