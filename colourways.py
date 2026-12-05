#!/usr/bin/env python3
"""Colourways: put a new dial on a watch we sell, then list it. Renders
/ops/colourways.html. The page is static; everything on it comes from
/ops/agent/api/colourways/* (colourways_http.py).
"""
import os
import sys

sys.path.insert(0, "/root/ops-dashboard")
from hub_shell import HUB_STYLE, hub_header, hub_footer, WHOAMI_JS

OUT = "/var/www/ops/colourways.html"

CSS = r"""
  .cw-steps{display:grid;grid-template-columns:1fr;gap:14px;align-items:start;}
  @media (min-width:860px){.cw-steps{grid-template-columns:1fr 1fr;}}
  .cw-card{background:var(--card);border:1px solid var(--border);border-radius:var(--r);
    padding:16px;box-shadow:var(--shadow);min-width:0;}
  .cw-h{display:flex;align-items:center;gap:10px;margin:0 0 12px;}
  .cw-n{flex:none;width:24px;height:24px;border-radius:50%;background:var(--ink);color:var(--bg);
    font-size:12px;font-weight:700;display:flex;align-items:center;justify-content:center;}
  .cw-h h2{font-size:15px;font-weight:700;margin:0;letter-spacing:-.01em;}
  .cw-h .cw-sp{flex:1;}
  .cw-link{background:none;border:0;padding:6px 0;color:var(--accent);font-size:13px;font-weight:600;
    cursor:pointer;min-height:32px;}
  .cw-link:hover{text-decoration:underline;}
  .cw-input{width:100%;min-height:40px;border:1px solid var(--border);border-radius:var(--r-s);
    background:var(--card);color:var(--ink);font:inherit;font-size:14px;padding:8px 12px;}
  .cw-input:focus{outline:2px solid color-mix(in srgb,var(--accent) 45%,transparent);outline-offset:1px;}
  .cw-label{display:block;font-size:12px;font-weight:650;color:var(--muted);margin:12px 0 6px;}

  .cw-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(104px,1fr));gap:8px;
    max-height:372px;overflow-y:auto;margin-top:10px;padding:2px;overscroll-behavior:contain;}
  .cw-w{display:flex;flex-direction:column;gap:4px;background:var(--card-2);border:1px solid var(--border);
    border-radius:var(--r-s);padding:6px;cursor:pointer;text-align:left;min-width:0;}
  .cw-w:hover{border-color:var(--border-2);}
  .cw-w img{width:100%;aspect-ratio:12/13;object-fit:cover;border-radius:6px;background:#f8f9f4;}
  .cw-w span{font-size:11.5px;line-height:1.3;color:var(--ink);display:-webkit-box;-webkit-line-clamp:2;
    -webkit-box-orient:vertical;overflow:hidden;}
  .cw-picked{display:flex;align-items:center;gap:12px;background:var(--card-2);border:1px solid var(--border);
    border-radius:var(--r-s);padding:8px;}
  .cw-picked img{width:64px;height:69px;object-fit:cover;border-radius:6px;flex:none;background:#f8f9f4;}
  .cw-picked .t{flex:1;min-width:0;font-size:14px;font-weight:650;color:var(--ink);line-height:1.35;}
  .cw-picked .s{display:block;font-size:12px;font-weight:500;color:var(--muted);margin-top:2px;}
  .cw-empty{font-size:13px;color:var(--muted);padding:18px 4px;text-align:center;}

  .cw-seg{display:flex;background:var(--card-2);border:1px solid var(--border);border-radius:999px;
    padding:3px;gap:2px;margin-bottom:12px;max-width:100%;}
  .cw-seg button{flex:1 1 0;border:0;background:none;padding:7px 12px;border-radius:999px;font-size:13px;
    font-weight:600;color:var(--muted);cursor:pointer;white-space:nowrap;min-height:34px;}
  .cw-view .cw-seg{display:inline-flex;}
  .cw-view .cw-seg button{flex:none;}
  .cw-seg button.on{background:var(--card);color:var(--ink);box-shadow:var(--shadow);}

  .cw-drop{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;
    border:1.5px dashed var(--border-2);border-radius:var(--r);padding:22px 14px;text-align:center;
    cursor:pointer;color:var(--muted);font-size:13px;background:var(--card-2);min-height:120px;}
  .cw-drop:hover,.cw-drop.over{border-color:var(--accent);color:var(--ink);}
  .cw-drop b{color:var(--ink);font-size:14px;}
  .cw-drop img{max-width:100%;max-height:220px;border-radius:var(--r-s);}

  .cw-dials{display:flex;flex-wrap:wrap;gap:10px;}
  .cw-d{display:flex;flex-direction:column;align-items:center;gap:5px;background:none;border:0;padding:0;
    cursor:pointer;width:72px;}
  .cw-d img{width:64px;height:64px;border-radius:50%;object-fit:cover;border:2px solid transparent;
    box-shadow:0 0 0 1px var(--border);transition:transform .15s var(--ease);}
  .cw-d span{font-size:12px;color:var(--body);}
  .cw-d.on img{border-color:var(--card);box-shadow:0 0 0 2.5px var(--accent);transform:scale(1.04);}
  .cw-d.on span{color:var(--ink);font-weight:650;}
  .cw-sheet{position:relative;margin-top:10px;border-radius:var(--r-s);overflow:hidden;cursor:crosshair;
    border:1px solid var(--border);}
  .cw-sheet img{display:block;width:100%;}
  .cw-tip{font-size:12px;color:var(--muted);margin:6px 0 0;}
  .cw-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px;}

  .cw-go{display:flex;flex-direction:column;align-items:center;gap:6px;margin:16px 0 26px;}
  .cw-go .btn.primary{min-height:46px;padding:10px 28px;font-size:15px;min-width:240px;justify-content:center;}
  .cw-go .btn[disabled]{opacity:.45;cursor:not-allowed;transform:none;}
  .cw-note{font-size:12px;color:var(--muted);text-align:center;max-width:560px;}

  .cw-sec{display:flex;align-items:baseline;gap:10px;margin:6px 0 10px;}
  .cw-sec h2{font-size:15px;font-weight:700;margin:0;}
  .cw-sec span{font-size:12px;color:var(--muted);}
  .cw-jobs{display:grid;grid-template-columns:1fr;gap:12px;}
  @media (min-width:700px){.cw-jobs{grid-template-columns:1fr 1fr;}}
  @media (min-width:1000px){.cw-jobs{grid-template-columns:1fr 1fr 1fr;}}
  .cw-job{background:var(--card);border:1px solid var(--border);border-radius:var(--r);overflow:hidden;
    box-shadow:var(--shadow);display:flex;flex-direction:column;min-width:0;}
  .cw-pics{display:grid;grid-template-columns:1fr 1fr;gap:1px;background:var(--border);}
  .cw-pics button{border:0;padding:0;background:#f8f9f4;cursor:zoom-in;position:relative;display:block;}
  .cw-pics img{width:100%;aspect-ratio:12/13;object-fit:cover;display:block;}
  .cw-pics em{position:absolute;left:6px;top:6px;font-style:normal;font-size:10.5px;font-weight:650;
    letter-spacing:.04em;text-transform:uppercase;background:rgba(25,25,24,.62);color:#fff;
    padding:2px 7px;border-radius:999px;}
  .cw-wait{aspect-ratio:12/13;display:flex;flex-direction:column;align-items:center;justify-content:center;
    gap:10px;background:var(--card-2);color:var(--muted);font-size:12px;text-align:center;padding:10px;}
  .cw-spin{width:22px;height:22px;border-radius:50%;border:2.5px solid var(--border-2);
    border-top-color:var(--accent);animation:cwspin .8s linear infinite;}
  @keyframes cwspin{to{transform:rotate(360deg)}}
  .cw-body{padding:12px 14px 14px;display:flex;flex-direction:column;gap:6px;flex:1;}
  .cw-title{font-size:14px;font-weight:650;color:var(--ink);line-height:1.35;}
  .cw-sub{font-size:12px;color:var(--muted);}
  .cw-err{font-size:12.5px;color:var(--bad);background:var(--bad-bg);border-radius:var(--r-s);padding:8px 10px;}
  .cw-warn{font-size:12.5px;color:var(--body);background:var(--accent-bg);border-radius:var(--r-s);padding:8px 10px;}
  .cw-acts{display:flex;gap:8px;flex-wrap:wrap;margin-top:auto;padding-top:6px;align-items:center;}
  .cw-acts .btn{min-height:38px;white-space:nowrap;}
  .cw-acts .cw-sp{flex:1;}
  .cw-x{background:none;border:0;color:var(--muted);font-size:12.5px;cursor:pointer;padding:8px 4px;min-height:38px;}
  .cw-x:hover{color:var(--bad);}
  .cw-pill{display:inline-block;font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;
    padding:2px 8px;border-radius:999px;background:var(--good-bg);color:var(--good);}
  .cw-pill.draft{background:var(--card-2);color:var(--muted);border:1px solid var(--border);}
  .cw-retry{display:flex;gap:8px;margin-top:4px;}
  .cw-retry .cw-input{min-height:38px;font-size:13px;}

  .cw-modal{position:fixed;inset:0;z-index:200;background:rgba(10,10,10,.55);display:flex;
    align-items:flex-end;justify-content:center;}
  @media (min-width:720px){.cw-modal{align-items:center;padding:24px;}}
  .cw-panel{background:var(--bg);width:100%;max-width:760px;max-height:92vh;overflow-y:auto;
    border-radius:16px 16px 0 0;padding:18px 18px calc(18px + env(safe-area-inset-bottom,0));
    box-shadow:var(--shadow-lg);}
  @media (min-width:720px){.cw-panel{border-radius:16px;}}
  .cw-ph{display:flex;align-items:center;gap:10px;margin-bottom:12px;}
  .cw-ph h2{font-size:17px;margin:0;flex:1;}
  .cw-close{background:var(--card-2);border:1px solid var(--border);border-radius:50%;width:36px;height:36px;
    cursor:pointer;color:var(--ink);font-size:18px;line-height:1;flex:none;}
  .cw-pub{display:grid;grid-template-columns:1fr;gap:16px;}
  @media (min-width:720px){.cw-pub{grid-template-columns:220px 1fr;}}
  .cw-pub .cw-shot img{width:100%;border-radius:var(--r-s);border:1px solid var(--border);background:#f8f9f4;}
  .cw-pair{display:flex;gap:6px;align-items:center;margin-bottom:6px;}
  .cw-pair .cw-input{min-height:36px;font-size:13px;}
  .cw-pair b{color:var(--muted);font-weight:500;flex:none;}
  .cw-pair .cw-x{flex:none;}
  .cw-desc{background:var(--card);border:1px solid var(--border);border-radius:var(--r-s);padding:10px 12px;
    max-height:220px;overflow-y:auto;font-size:13px;line-height:1.55;}
  .cw-desc p{margin:0 0 8px;} .cw-desc ul{margin:0 0 8px;padding-left:18px;}
  .cw-desc mark{background:color-mix(in srgb,var(--accent) 28%,transparent);color:var(--ink);
    border-radius:3px;padding:0 2px;}
  .cw-facts{margin:12px 0 0;display:grid;grid-template-columns:auto 1fr;gap:6px 14px;font-size:13px;}
  .cw-facts dt{color:var(--muted);}
  .cw-facts dd{margin:0;color:var(--ink);min-width:0;overflow-wrap:anywhere;}
  .cw-msgs{display:flex;flex-direction:column;gap:6px;margin-top:12px;}
  .cw-foot{display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap;margin-top:16px;}
  .cw-foot .btn{min-height:42px;justify-content:center;}
  .cw-foot .btn[disabled]{opacity:.45;cursor:not-allowed;}
  @media (max-width:520px){.cw-foot .btn{flex:1 1 100%;}}

  /* several watches and several dials */
  .cw-plist{display:flex;flex-direction:column;gap:8px;margin-bottom:10px;}
  .cw-plist[hidden]{display:none;}
  .cw-w{position:relative;}
  .cw-w.on{border-color:var(--accent);box-shadow:0 0 0 1.5px var(--accent);}
  .cw-w.on::after{content:'✓';position:absolute;top:10px;right:10px;width:22px;height:22px;border-radius:50%;
    background:var(--accent);color:#fff;font-size:13px;font-weight:700;display:flex;align-items:center;justify-content:center;}
  .cw-dcols{display:flex;flex-direction:column;gap:6px;}
  .cw-dcol{display:flex;align-items:center;gap:8px;}
  .cw-dcol img{width:36px;height:36px;border-radius:50%;object-fit:cover;flex:none;box-shadow:0 0 0 1px var(--border);}
  .cw-dcol .cw-input{min-height:38px;font-size:14px;}
  .cw-dialnote{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--muted);line-height:1.35;}
  .cw-dialnote img{width:30px;height:30px;border-radius:50%;object-fit:cover;flex:none;box-shadow:0 0 0 1px var(--border);}
  .cw-sel{display:inline-flex;align-items:center;gap:8px;font-size:13px;font-weight:650;color:var(--ink);
    min-height:38px;cursor:pointer;}
  .cw-sel input{width:18px;height:18px;accent-color:var(--accent);}
  .cw-job.picked{border-color:var(--accent);box-shadow:0 0 0 1.5px var(--accent);}
  .cw-jt{margin-left:auto;display:flex;gap:14px;}
  .cw-bar{position:sticky;bottom:calc(var(--nav-h,60px) + env(safe-area-inset-bottom,0px) + 10px);z-index:50;
    display:flex;align-items:center;gap:10px;background:var(--ink);color:var(--bg);border-radius:999px;
    padding:6px 6px 6px 18px;margin:14px auto 0;max-width:520px;box-shadow:var(--shadow-lg);}
  .cw-bar[hidden]{display:none;}
  @media (min-width:760px){.cw-bar{bottom:16px;}}
  .cw-bar span{flex:1;font-size:13.5px;font-weight:650;}
  .cw-bar .btn{min-height:40px;}
  .cw-bar .btn.primary{background:var(--bg);color:var(--ink);border-color:var(--bg);}
  .cw-bar .btn[disabled]{opacity:.45;cursor:not-allowed;}
  .cw-blist{display:flex;flex-direction:column;gap:8px;margin:12px 0;}
  .cw-brow{display:flex;gap:10px;align-items:flex-start;background:var(--card);border:1px solid var(--border);
    border-radius:var(--r-s);padding:8px;}
  .cw-brow img{width:52px;height:56px;object-fit:cover;border-radius:6px;flex:none;background:#f8f9f4;}
  .cw-brow > div{flex:1;min-width:0;display:flex;flex-direction:column;gap:4px;}

  .cw-view{display:flex;flex-direction:column;align-items:center;gap:12px;}
  .cw-view img{max-width:100%;max-height:72vh;border-radius:var(--r-s);background:#f8f9f4;}
"""

JS = r"""
(function(){
var API='/ops/agent/api/colourways';
var S={watches:null,picked:[],showGrid:false,baseUpload:null,mode:'dial',sheet:null,dials:[],colours:{},
       lookUpload:null,jobs:[],admin:false,engines:{},busy:false,poll:null,selecting:false,sel:{}};
function $(id){return document.getElementById(id);}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function toast(m){var t=$('toast');if(!t)return;t.textContent=m;t.classList.add('show');
  clearTimeout(toast.t);toast.t=setTimeout(function(){t.classList.remove('show');},3200);}
function req(path,body){
  var o=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
  return fetch(API+path,o).then(function(r){
    return r.json().catch(function(){return {};}).then(function(j){
      if(!r.ok)throw new Error(j.error||('Something went wrong ('+r.status+')'));return j;});});}
function rupees(n){return '₹'+Number(n).toLocaleString('en-IN');}

/* A photo from this computer, made upright and no bigger than it needs to be
   before it is sent: phone photos are often 5-10 MB. */
function shrink(file,max){
  max=max||2400;
  return new Promise(function(ok,bad){
    if(!/^image\//.test(file.type||'')){bad(new Error('That is not a photo.'));return;}
    var url=URL.createObjectURL(file),img=new Image();
    img.onload=function(){
      var w=img.naturalWidth,h=img.naturalHeight,s=Math.min(1,max/Math.max(w,h));
      var c=document.createElement('canvas');c.width=Math.round(w*s);c.height=Math.round(h*s);
      var x=c.getContext('2d');x.fillStyle='#fff';x.fillRect(0,0,c.width,c.height);
      x.drawImage(img,0,0,c.width,c.height);URL.revokeObjectURL(url);
      ok(c.toDataURL('image/jpeg',0.92));};
    img.onerror=function(){URL.revokeObjectURL(url);bad(new Error('That photo could not be opened.'));};
    img.src=url;});}
function pickFile(cb){
  var i=document.createElement('input');i.type='file';i.accept='image/*';
  i.onchange=function(){if(i.files&&i.files[0])cb(i.files[0]);};i.click();}
function dropZone(el,cb){
  el.addEventListener('dragover',function(e){e.preventDefault();el.classList.add('over');});
  el.addEventListener('dragleave',function(){el.classList.remove('over');});
  el.addEventListener('drop',function(e){e.preventDefault();el.classList.remove('over');
    var f=e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files[0];if(f)cb(f);});}

/* ---------------------------------------------------------------- 1. watch */
function ensureWatches(){
  if(S.watches)return Promise.resolve(S.watches);
  if(!S.wload)S.wload=req('/catalogue').then(function(j){S.watches=j.watches||[];return S.watches;})
    .catch(function(e){S.wload=null;throw e;});
  return S.wload;}
function loadWatches(){
  var g=$('cw-wgrid');if(g)g.innerHTML='<div class="cw-empty">Loading the store…</div>';
  ensureWatches().then(fillGrid).catch(function(e){var g2=$('cw-wgrid');
    if(g2)g2.innerHTML='<div class="cw-empty">'+esc(e.message)+'</div>';});}
function baseCount(){return S.picked.length+(S.baseUpload?1:0);}
function isPicked(w){return S.picked.some(function(p){return p.id===w.id;});}
/* Several watches can be picked: each picked dial goes on every one of them. */
function drawWatches(){
  $('cw-watch').innerHTML='<div class="cw-plist" id="cw-plist"></div><div id="cw-wpick"></div>';
  drawPicked();drawPicker();}
function drawPicked(){
  var box=$('cw-plist');
  box.innerHTML=S.picked.map(function(w,i){
    return '<div class="cw-picked"><img alt="" src="'+esc(w.thumb)+'"><div class="t">'+esc(w.title)+
      '<span class="s">'+(w.price?rupees(w.price):'')+'</span></div><button type="button" class="cw-x" data-unpick="'+i+
      '" aria-label="Remove '+esc(w.title)+'">Remove</button></div>';}).join('')+
    (S.baseUpload?'<div class="cw-picked"><img alt="" src="'+esc(S.baseUpload)+'"><div class="t">Your photo'+
      '<span class="s">You will pick which listing to copy when you publish.</span></div>'+
      '<button type="button" class="cw-x" data-unpick="up" aria-label="Remove your photo">Remove</button></div>':'');
  box.hidden=!baseCount();
  Array.prototype.forEach.call(box.querySelectorAll('[data-unpick]'),function(b){b.onclick=function(){
    var k=b.getAttribute('data-unpick');if(k==='up')S.baseUpload=null;else S.picked.splice(+k,1);
    if(!baseCount())S.showGrid=false;
    drawPicked();if(!$('cw-wgrid')||!baseCount())drawPicker();else markGrid();ready();};});}
function drawPicker(){
  var box=$('cw-wpick'),open=!baseCount()||S.showGrid;
  if(!open){
    box.innerHTML='<div class="cw-row"><button type="button" class="cw-link" id="cw-wmore">+ Add another watch</button></div>';
    $('cw-wmore').onclick=function(){S.showGrid=true;drawPicker();var q=$('cw-q');if(q)q.focus();};
    return;}
  box.innerHTML='<input class="cw-input" id="cw-q" type="search" placeholder="Search the store, e.g. geometric" '+
    'aria-label="Search watches"><div class="cw-grid" id="cw-wgrid"></div>'+
    '<div class="cw-row"><button type="button" class="cw-link" id="cw-wup">'+
    (S.baseUpload?'Use a different photo of yours':'Or upload a watch photo')+'</button>'+
    (baseCount()?'<span style="flex:1"></span><button type="button" class="cw-link" id="cw-wdone">Done picking</button>':'')+'</div>';
  $('cw-q').oninput=fillGrid;
  $('cw-wup').onclick=function(){pickFile(function(f){shrink(f).then(function(d){
    S.baseUpload=d;drawPicked();drawPicker();ready();}).catch(function(e){toast(e.message);});});};
  var done=$('cw-wdone');if(done)done.onclick=function(){S.showGrid=false;drawPicker();};
  if(!S.watches){loadWatches();return;}
  fillGrid();}
function markGrid(){
  Array.prototype.forEach.call(document.querySelectorAll('#cw-wgrid .cw-w'),function(b){
    var on=isPicked(S.watches[+b.getAttribute('data-i')]);
    b.classList.toggle('on',on);b.setAttribute('aria-pressed',on?'true':'false');});}
function fillGrid(){
  var g=$('cw-wgrid');if(!g)return;
  var q=(($('cw-q')||{}).value||'').trim().toLowerCase(),words=q.split(/\s+/).filter(Boolean);
  var list=(S.watches||[]).filter(function(w){var t=(w.title+' '+w.type).toLowerCase();
    return words.every(function(x){return t.indexOf(x)>=0;});});
  if(!list.length){g.innerHTML='<div class="cw-empty">No watch matches that.</div>';return;}
  g.innerHTML=list.slice(0,120).map(function(w){return '<button type="button" class="cw-w" aria-pressed="false" data-i="'+
    S.watches.indexOf(w)+'"><img loading="lazy" alt="" src="'+esc(w.thumb)+'"><span>'+esc(w.title)+'</span></button>';}).join('');
  markGrid();
  Array.prototype.forEach.call(g.querySelectorAll('.cw-w'),function(b){b.onclick=function(){
    var w=S.watches[+b.getAttribute('data-i')];
    if(isPicked(w))S.picked=S.picked.filter(function(p){return p.id!==w.id;});else S.picked.push(w);
    S.showGrid=true;drawPicked();markGrid();
    if(!$('cw-wdone'))drawPicker();
    ready();};});}

/* ----------------------------------------------------------------- 2. look */
function setMode(m){
  S.mode=m;
  Array.prototype.forEach.call(document.querySelectorAll('#cw-seg button'),function(b){
    b.classList.toggle('on',b.getAttribute('data-m')===m);});
  $('cw-colourbox').hidden=m==='dial';
  drawLook();ready();}
function dialOf(n){return ((S.sheet||{}).dials||[]).filter(function(d){return d.n===n;})[0]||{};}
function dialColour(n){return S.colours[n]!=null?S.colours[n]:(dialOf(n).colour||'');}
function drawLook(){
  var box=$('cw-look');
  if(S.mode==='look'){
    box.innerHTML='<div class="cw-drop" id="cw-ldrop">'+(S.lookUpload?'<img alt="" src="'+esc(S.lookUpload)+'">'+
      '<span>Tap to use a different photo</span>':'<b>Add a photo of the watch to copy</b>'+
      '<span>Its dial, bezel and metal colours go onto your watch. Its brand and logo do not.</span>')+'</div>';
    var z=$('cw-ldrop'),take=function(f){shrink(f,1600).then(function(d){S.lookUpload=d;drawLook();ready();})
      .catch(function(e){toast(e.message);});};
    z.onclick=function(){pickFile(take);};dropZone(z,take);return;}
  if(!S.sheet||!S.sheet.dials){
    box.innerHTML='<div class="cw-drop" id="cw-sdrop"><b>Add a photo of loose dials</b>'+
      '<span>One or several on a table. Each dial is found and cut out for you.</span></div>';
    var z2=$('cw-sdrop');z2.onclick=function(){pickFile(addSheet);};dropZone(z2,addSheet);return;}
  var h='<div class="cw-dials">'+S.sheet.dials.map(function(d){
    var on=S.dials.indexOf(d.n)>=0;
    return '<button type="button" class="cw-d'+(on?' on':'')+'" aria-pressed="'+(on?'true':'false')+'" data-n="'+d.n+
      '"><img alt="" src="'+esc(d.url)+'"><span>'+esc(dialColour(d.n)||('Dial '+d.n))+'</span></button>';}).join('')+'</div>';
  if(!S.sheet.dials.length)h='<div class="cw-empty">No dials found on that photo. Tap one on the photo below.</div>';
  else if(!S.dials.length)h+='<p class="cw-tip">Tap one or more dials. Each one goes on every watch you picked.</p>';
  else h+='<label class="cw-label">Colour name on the store, for each dial</label><div class="cw-dcols">'+
    S.dials.map(function(n){var d=dialOf(n);return '<div class="cw-dcol"><img alt="" src="'+esc(d.url)+
      '"><input class="cw-input" maxlength="40" data-dc="'+n+'" value="'+esc(dialColour(n))+
      '" placeholder="e.g. Purple" aria-label="Colour name for dial '+n+'"></div>';}).join('')+'</div>';
  h+='<div class="cw-row"><button type="button" class="cw-link" id="cw-miss">'+
    (S.showSheet?'Hide the photo':'Missing a dial? Tap it on the photo')+'</button>'+
    '<span class="cw-sp" style="flex:1"></span><button type="button" class="cw-link" id="cw-newsheet">Use another dial photo</button></div>';
  if(S.showSheet||!S.sheet.dials.length)h+='<div class="cw-sheet" id="cw-sheet"><img alt="Dial photo" src="'+esc(S.sheet.url)+'"></div>'+
    '<p class="cw-tip">Tap the middle of a dial to add it.</p>';
  box.innerHTML=h;
  Array.prototype.forEach.call(box.querySelectorAll('.cw-d'),function(b){b.onclick=function(){
    var n=+b.getAttribute('data-n'),i=S.dials.indexOf(n);
    if(i>=0)S.dials.splice(i,1);else S.dials.push(n);drawLook();ready();};});
  Array.prototype.forEach.call(box.querySelectorAll('[data-dc]'),function(inp){inp.oninput=function(){
    S.colours[+inp.getAttribute('data-dc')]=inp.value;};});
  $('cw-miss').onclick=function(){S.showSheet=!S.showSheet;drawLook();};
  $('cw-newsheet').onclick=function(){pickFile(addSheet);};
  var sh=$('cw-sheet');
  if(sh)sh.onclick=function(e){
    var r=sh.getBoundingClientRect(),fx=(e.clientX-r.left)/r.width,fy=(e.clientY-r.top)/r.height;
    toast('Looking for a dial there…');
    req('/sheet/tap',{sheet_id:S.sheet.id,fx:fx,fy:fy}).then(function(j){
      S.sheet=j.sheet;if(S.dials.indexOf(j.n)<0)S.dials.push(j.n);S.showSheet=false;
      drawLook();ready();toast('Dial added.');})
      .catch(function(e2){toast(e2.message);});};}
function addSheet(f){
  $('cw-look').innerHTML='<div class="cw-wait" style="aspect-ratio:auto;min-height:120px;border-radius:var(--r)">'+
    '<div class="cw-spin"></div>Finding the dials…</div>';
  shrink(f).then(function(d){return req('/sheet',{image:d});}).then(function(j){
    S.sheet=j.sheet;S.dials=[];S.colours={};S.showSheet=false;drawLook();ready();
    toast(S.sheet.dials.length?('Found '+S.sheet.dials.length+' dial'+(S.sheet.dials.length===1?'':'s')+'.'):'No dials found. Tap one on the photo.');})
  .catch(function(e){toast(e.message);drawLook();});}

/* ------------------------------------------------------------------ 3. make */
var MAX=24;
function pictureCount(){return baseCount()*(S.mode==='dial'?S.dials.length:(S.lookUpload?1:0));}
function ready(){
  var n=pictureCount(),ok=n>0&&n<=MAX&&!S.busy,b=$('cw-make');
  b.disabled=!ok;b.textContent=n>1?'Make '+n+' pictures':'Make the picture';
  var why='';
  if(!baseCount())why='Pick a watch.';
  else if(S.mode==='dial'&&!S.dials.length)why='Pick a dial.';
  else if(S.mode==='look'&&!S.lookUpload)why='Add the reference photo.';
  else if(n>MAX)why='That is '+n+' pictures. Make up to '+MAX+' at a time.';
  $('cw-why').textContent=why||engineNote(n);}
function engineNote(n){
  if(S.mode==='look')return 'Takes about half a minute'+(n>1?' each':'')+'. Your watch keeps its shape and angle; '+
    'its colours follow the reference. Its brand and logo are not copied.';
  return (n>1?n+' pictures, made one after another, about 15 seconds each. ':'Made in about 15 seconds. ')+
    'Only the dial surface changes: each watch keeps its own hands, markers, logo and print, so pick watches '+
    'whose dial is the same design as the loose dial.';}
function make(){
  if(S.busy)return;S.busy=true;ready();
  var bases=S.picked.map(function(w){return {product_id:w.id};});
  if(S.baseUpload)bases.push({upload:S.baseUpload});
  var body={mode:S.mode,bases:bases};
  if(S.mode==='dial')body.dials=S.dials.map(function(n){
    return {sheet_id:S.sheet.id,n:n,colour:String(dialColour(n)).trim()};});
  else{body.look={upload:S.lookUpload};body.colour=$('cw-colour').value.trim();}
  req('/make',body).then(function(j){
    var made=j.jobs||[j.job],ids=made.map(function(x){return x.id;});
    S.jobs=made.slice().reverse().concat(S.jobs.filter(function(x){return ids.indexOf(x.id)<0;}));
    drawJobs();watch();
    toast(made.length>1?made.length+' pictures are queued.':'Making the picture…');
    var el=document.querySelector('.cw-job');if(el)el.scrollIntoView({behavior:'smooth',block:'nearest'});})
  .catch(function(e){toast(e.message);}).then(function(){S.busy=false;ready();});}

/* ------------------------------------------------------------------- jobs */
function ago(ts){
  if(!ts)return '';var d=new Date(ts.replace(' ','T')+'Z'),s=(Date.now()-d)/1000;
  if(s<60)return 'just now';if(s<3600)return Math.round(s/60)+' min ago';
  if(s<86400)return Math.round(s/3600)+' h ago';return d.toLocaleDateString('en-IN',{day:'numeric',month:'short'});}
function canSelect(j){return j.status==='made'&&!j.admin_url;}
function jobCard(j){
  var f=j.files||{},look=j.mode==='look'?'look':'dial',code=j.maker==='code';
  var right=j.status==='working'?'<div class="cw-wait"><div class="cw-spin"></div>'+esc(j.step||'Working')+'…</div>'
    :j.status==='queued'?'<div class="cw-wait">Waiting its turn</div>'
    :(f.thumb?'<button type="button" data-view="'+j.id+'"><img alt="New" src="'+esc(f.thumb)+'"><em>New</em></button>'
    :'<div class="cw-wait">No picture</div>');
  var left=f.base?'<button type="button" data-view="'+j.id+'" data-orig="1"><img alt="Original" src="'+esc(f.base)+
    '"><em>Original</em></button>':'<div class="cw-wait"></div>';
  var colour=j.colour?esc(j.colour)+' '+(look==='dial'?'dial':'look'):(look==='dial'?'New dial':'New look');
  var h='<article class="cw-job'+(S.selecting&&S.sel[j.id]?' picked':'')+'" data-id="'+j.id+'"><div class="cw-pics">'+left+right+
    '</div><div class="cw-body"><div class="cw-title">'+esc(j.base_title||'Uploaded photo')+'</div>'+
    '<div class="cw-sub">'+colour+' · '+esc(ago(j.created_at))+'</div>';
  /* The code swap fits the loose dial itself under the watch's own hands: say so next to the dial it used
     (only on a picture the transplant made: one from before it has no hands_reach in its info). */
  if(code&&f.look&&j.status!=='failed'&&(j.info||{}).hands_reach)h+='<div class="cw-dialnote"><img alt="" src="'+esc(f.look)+'"><span>This loose dial, '+
    'fitted under the watch\'s own hands.</span></div>';
  if(j.status==='failed')h+='<div class="cw-err">'+esc(j.error||'That did not work.')+'</div>';
  if(j.status==='made'&&j.tlco_error)h+='<div class="cw-warn">The TLCO logo picture did not come out: '+esc(j.tlco_error)+'</div>';
  if(j.status==='published'){
    h+='<div class="cw-sub"><span class="cw-pill'+(j.product_status==='ACTIVE'?'':' draft')+'">'+
      (j.product_status==='ACTIVE'?'Live':'Hidden draft')+'</span> '+
      (j.store_url&&j.product_status==='ACTIVE'?'<a href="'+esc(j.store_url)+'" target="_blank" rel="noopener">View on the site ↗</a> · ':'')+
      (j.admin_url?'<a href="'+esc(j.admin_url)+'" target="_blank" rel="noopener">Open in Shopify ↗</a>':'')+'</div>';}
  var stuck=!!j.admin_url&&j.status!=='published';
  if(stuck)h+='<div class="cw-err">Publishing stopped part-way'+(j.publish_error?': '+esc(j.publish_error):'.')+
    ' A hidden draft is in Shopify; it is not on the site. <a href="'+esc(j.admin_url)+
    '" target="_blank" rel="noopener">Open it in Shopify ↗</a></div>';
  if(!stuck&&(j.status==='made'||j.status==='failed'||j.status==='queued')){
    /* a code swap comes out the same every time, so only an engine picture gets Try again
       with a note; a code picture made or refused before the dial transplant went in
       (5 Dec 2026 13:00 UTC; its info has no hands_reach) can be made again with it, in one
       tap. A refusal saves no info, so the date keeps the button off pictures the
       transplant itself refused. */
    var again=!code&&j.status!=='queued';
    var remake=code&&(j.status==='made'||j.status==='failed')&&!(j.info||{}).hands_reach&&
      String(j.created_at||'')<'2026-12-05 13:00:00';
    if(again)h+='<div class="cw-retry" data-retry="'+j.id+'" hidden><input class="cw-input" maxlength="300" '+
      'placeholder="What should change? (optional)"><button type="button" class="btn" data-again="'+j.id+'">Make it again</button></div>';
    h+='<div class="cw-acts">';
    if(j.status==='made'){
      if(S.selecting&&S.admin)h+='<label class="cw-sel"><input type="checkbox" data-sel="'+j.id+'"'+(S.sel[j.id]?' checked':'')+'> Select</label>';
      else h+=S.admin?'<button type="button" class="btn primary" data-pub="'+j.id+'">Publish…</button>'
        :'<span class="cw-sub">Ask an admin to publish it.</span>';}
    if(again)h+='<button type="button" class="btn" data-try="'+j.id+'">Try again</button>';
    if(remake)h+='<button type="button" class="btn" data-remake="'+j.id+'">Make it again</button>';
    h+='<span class="cw-sp"></span><button type="button" class="cw-x" data-del="'+j.id+'">'+
      (j.status==='queued'?'Take out of the queue':'Delete')+'</button></div>';}
  return h+'</div></article>';}
function drawJobs(){
  var box=$('cw-jobs');
  $('cw-count').textContent=S.jobs.length?String(S.jobs.length):'';
  Object.keys(S.sel).forEach(function(id){var j=find(id);if(!j||!canSelect(j))delete S.sel[id];});
  var ready_=S.jobs.filter(canSelect),tools=$('cw-jtools');
  if(S.selecting&&!ready_.length)S.selecting=false;
  tools.innerHTML=!S.admin||!ready_.length?'':S.selecting
    ?'<button type="button" class="cw-link" id="cw-selall">Select all '+ready_.length+'</button>'+
     '<button type="button" class="cw-link" id="cw-selend">Cancel</button>'
    :'<button type="button" class="cw-link" id="cw-selstart">Select to publish</button>';
  var st=$('cw-selstart');if(st)st.onclick=function(){S.selecting=true;S.sel={};drawJobs();};
  var en=$('cw-selend');if(en)en.onclick=function(){S.selecting=false;S.sel={};drawJobs();};
  var al=$('cw-selall');if(al)al.onclick=function(){ready_.forEach(function(j){S.sel[j.id]=true;});drawJobs();};
  drawBar();
  if(!S.jobs.length){box.innerHTML='<div class="cw-empty">Pictures you make show up here.</div>';return;}
  box.innerHTML=S.jobs.map(jobCard).join('');}
function drawBar(){
  var bar=$('cw-bar'),n=Object.keys(S.sel).length;
  bar.hidden=!S.selecting;
  if(!S.selecting)return;
  bar.innerHTML='<span>'+(n?n+' selected':'Tick the pictures to publish')+'</span>'+
    '<button type="button" class="btn primary" id="cw-bpub"'+(n?'':' disabled')+'>Publish '+(n||'')+'…</button>';
  $('cw-bpub').onclick=openBulk;}
function find(id){return S.jobs.filter(function(j){return j.id===+id;})[0];}
function refresh(){
  return req('/state').then(function(j){
    S.jobs=j.jobs||[];S.admin=!!j.admin;S.engines=j.engines||{};
    if(!S.sheet&&j.sheet){S.sheet=j.sheet;drawLook();}
    drawJobs();ready();watch();});}
function watch(){
  var busy=S.jobs.some(function(j){return j.status==='working'||j.status==='queued';});
  if(busy&&!S.poll)S.poll=setInterval(function(){refresh().catch(function(){});},2500);
  if(!busy&&S.poll){clearInterval(S.poll);S.poll=null;}}
$('cw-jobs').addEventListener('change',function(e){
  var c=e.target.closest('[data-sel]');if(!c)return;
  var id=+c.getAttribute('data-sel');if(c.checked)S.sel[id]=true;else delete S.sel[id];
  var card=c.closest('.cw-job');if(card)card.classList.toggle('picked',c.checked);drawBar();});
$('cw-jobs').addEventListener('click',function(e){
  var b=e.target.closest('button');if(!b)return;
  if(b.hasAttribute('data-view'))return view(find(b.getAttribute('data-view')),b.hasAttribute('data-orig'));
  if(b.hasAttribute('data-try')){var r=document.querySelector('[data-retry="'+b.getAttribute('data-try')+'"]');
    r.hidden=!r.hidden;if(!r.hidden)r.querySelector('input').focus();return;}
  if(b.hasAttribute('data-again')){var id=+b.getAttribute('data-again'),
    note=document.querySelector('[data-retry="'+id+'"] input').value.trim();b.disabled=true;
    req('/retry',{id:id,note:note}).then(function(j){S.jobs=S.jobs.map(function(x){return x.id===id?j.job:x;});
      drawJobs();watch();}).catch(function(e2){toast(e2.message);b.disabled=false;});return;}
  if(b.hasAttribute('data-remake')){var rid=+b.getAttribute('data-remake');b.disabled=true;
    req('/retry',{id:rid}).then(function(j){S.jobs=S.jobs.map(function(x){return x.id===rid?j.job:x;});
      drawJobs();watch();}).catch(function(e4){toast(e4.message);b.disabled=false;});return;}
  if(b.hasAttribute('data-del')){var d=+b.getAttribute('data-del'),q=(find(d)||{}).status==='queued';
    if(!confirm(q?'Take this picture out of the queue? It will not be made.':
      'Delete this picture? It is not on the store, so nothing else changes.'))return;
    req('/discard',{id:d}).then(function(){S.jobs=S.jobs.filter(function(x){return x.id!==d;});delete S.sel[d];drawJobs();})
      .catch(function(e3){toast(e3.message);});return;}
  if(b.hasAttribute('data-pub'))return openPublish(find(b.getAttribute('data-pub')));});

/* ------------------------------------------------------------------ viewer */
function modal(inner){
  var m=document.createElement('div');m.className='cw-modal';m.innerHTML='<div class="cw-panel">'+inner+'</div>';
  document.body.appendChild(m);document.body.style.overflow='hidden';
  function close(){m.remove();document.body.style.overflow='';document.removeEventListener('keydown',key);}
  function key(e){if(e.key==='Escape')close();}
  m.addEventListener('click',function(e){if(e.target===m||e.target.closest('.cw-close'))close();});
  document.addEventListener('keydown',key);
  return {el:m,close:close};}
function view(j,orig){
  if(!j)return;var f=j.files||{},tabs=[['result','New',f.result],['base','Original',f.base]];
  if(f.result_tlco)tabs.push(['tlco','TLCO logo',f.result_tlco]);
  if(f.look)tabs.push(['look',j.mode==='look'?'Reference':'Dial',f.look]);
  tabs=tabs.filter(function(t){return t[2];});
  var cur=orig?'base':'result';
  var m=modal('<div class="cw-ph"><h2>'+esc(j.base_title||'Picture')+'</h2><button class="cw-close" aria-label="Close">×</button></div>'+
    '<div class="cw-view"><div class="cw-seg" id="cw-vseg">'+tabs.map(function(t){return '<button type="button" data-k="'+t[0]+'">'+t[1]+'</button>';}).join('')+
    '</div><img id="cw-vimg" alt=""></div>');
  function show(k){var t=tabs.filter(function(x){return x[0]===k;})[0]||tabs[0];
    m.el.querySelector('#cw-vimg').src=t[2];
    Array.prototype.forEach.call(m.el.querySelectorAll('#cw-vseg button'),function(b){b.classList.toggle('on',b.getAttribute('data-k')===t[0]);});}
  m.el.querySelector('#cw-vseg').addEventListener('click',function(e){var b=e.target.closest('button');if(b)show(b.getAttribute('data-k'));});
  show(cur);}

/* ----------------------------------------------------------------- publish */
function openPublish(j){
  if(!j)return;
  var P={id:j.id,pairs:null,title:'',copy_from:j.copy_product_id||null,plan:null,timer:null,sending:false};
  var m=modal('<div class="cw-ph"><h2>Put it on timelabsco.in</h2><button class="cw-close" aria-label="Close">×</button></div>'+
    '<div class="cw-pub"><div class="cw-shot"><img alt="" src="'+esc((j.files||{}).thumb||'')+'"></div><div id="cw-pform">'+
    '<div class="cw-empty">Working out the listing…</div></div></div>');
  function body(){var o={id:P.id};if(P.pairs)o.pairs=P.pairs;if(P.title)o.title=P.title;if(P.copy_from)o.copy_from=P.copy_from;return o;}
  function load(){
    var seq=P.seq=(P.seq||0)+1;
    req('/plan',body()).then(function(r){if(seq!==P.seq)return;
      var first=!P.plan;P.plan=r.plan;if(!P.pairs)P.pairs=r.plan.pairs.map(function(x){return x.slice();});
      if(first||!m.el.querySelector('#cw-ptitle'))drawForm();else drawPlan();})
    .catch(function(e){if(seq!==P.seq)return;
      if(!m.el.querySelector('#cw-pplan')){m.el.querySelector('#cw-pform').innerHTML=copyPicker()+'<div id="cw-pplan"></div>';wireCopy();}
      m.el.querySelector('#cw-pplan').innerHTML='<div class="cw-msgs"><div class="cw-err">'+esc(e.message)+'</div></div>';});}
  function later(){clearTimeout(P.timer);P.timer=setTimeout(load,650);}
  function copyPicker(){
    if(j.base_kind!=='upload')return '';
    var opts=(S.watches||[]).map(function(w){return '<option value="'+esc(w.id)+'"'+(w.id===P.copy_from?' selected':'')+'>'+esc(w.title)+'</option>';}).join('');
    return '<label class="cw-label" for="cw-copy">Copy the description and choices from</label>'+
      '<select class="cw-input" id="cw-copy"><option value="">'+(S.watches?'Pick a listing…':'Loading the store…')+'</option>'+opts+'</select>';}
  function wireCopy(){var c=m.el.querySelector('#cw-copy');if(!c)return;
    c.onchange=function(){P.copy_from=c.value||null;P.pairs=null;P.title='';P.plan=null;
      if(P.copy_from){m.el.querySelector('#cw-pform').innerHTML=copyPicker()+'<div class="cw-empty">Working out the listing…</div>';wireCopy();load();}};
    if(!S.watches)ensureWatches().then(function(){var c2=m.el.querySelector('#cw-copy');
      if(c2){var tmp=document.createElement('div');tmp.innerHTML=copyPicker();c2.replaceWith(tmp.querySelector('select'));}
      wireCopy();}).catch(function(){});}
  function drawForm(){
    var f=m.el.querySelector('#cw-pform');
    f.innerHTML=copyPicker()+
      '<label class="cw-label" for="cw-ptitle">Name on the store</label>'+
      '<input class="cw-input" id="cw-ptitle" maxlength="120" value="'+esc(P.title||P.plan.title)+'">'+
      '<label class="cw-label">Words changed in the name and description</label><div id="cw-pairs">'+
      (P.pairs||[]).map(function(x,i){return '<div class="cw-pair"><input class="cw-input" data-pi="'+i+'" data-pk="0" value="'+esc(x[0])+
        '" aria-label="Old word" placeholder="Old word"><b>→</b><input class="cw-input" data-pi="'+i+'" data-pk="1" value="'+esc(x[1])+
        '" aria-label="New word" placeholder="New word"><button type="button" class="cw-x" data-prm="'+i+'" aria-label="Remove">×</button></div>';}).join('')+
      '</div><button type="button" class="cw-link" id="cw-padd">+ Change another word</button><div id="cw-pplan"></div>';
    wireCopy();
    f.querySelector('#cw-ptitle').oninput=function(e){P.title=e.target.value.trim();later();};
    Array.prototype.forEach.call(f.querySelectorAll('[data-pi]'),function(i){i.oninput=function(){
      P.pairs[+i.getAttribute('data-pi')][+i.getAttribute('data-pk')]=i.value;P.title='';later();};});
    Array.prototype.forEach.call(f.querySelectorAll('[data-prm]'),function(b){b.onclick=function(){
      P.pairs.splice(+b.getAttribute('data-prm'),1);P.title='';drawForm();load();};});
    f.querySelector('#cw-padd').onclick=function(){P.pairs.push(['','']);drawForm();
      var ins=f.querySelectorAll('[data-pk="0"]');if(ins.length)ins[ins.length-1].focus();};
    drawPlan();}
  function drawPlan(){
    var p=P.plan,box=m.el.querySelector('#cw-pplan');if(!box)return;
    var t=m.el.querySelector('#cw-ptitle');
    if(t){t.placeholder=p.title;if(!P.title&&document.activeElement!==t)t.value=p.title;}
    var shown=p.photos-p.gallery;
    box.innerHTML='<label class="cw-label">Description <span style="font-weight:500">(changed words are highlighted)</span></label>'+
      '<div class="cw-desc">'+(p.preview_html||'<span class="cw-sub">No description.</span>')+'</div>'+
      '<dl class="cw-facts"><dt>Address</dt><dd>'+esc(p.url.replace('https://',''))+'</dd>'+
      '<dt>Price</dt><dd>'+(p.prices.length?p.prices.map(rupees).join(' – '):'—')+', the same as '+esc(p.source.title)+'</dd>'+
      '<dt>Choices</dt><dd>'+esc((p.options||[]).join(' · ')||(p.variants+' choices'))+'</dd>'+
      '<dt>Photos</dt><dd>'+(shown>1?'The new picture and its TLCO logo twin':'The new picture')+
        (p.gallery?', then '+p.gallery+' more from the original':'')+'</dd>'+
      '<dt>Shop by look</dt><dd>'+esc(p.look_label||'Unchanged')+'</dd>'+
      '<dt>Shown on</dt><dd>'+esc((p.sales_channels||[]).join(', ')||'Online Store')+'</dd></dl>'+
      '<div class="cw-msgs">'+(p.problems||[]).map(function(x){return '<div class="cw-err">'+esc(x)+'</div>';}).join('')+
      (p.notes||[]).map(function(x){return '<div class="cw-warn">'+esc(x)+'</div>';}).join('')+'</div>'+
      '<div class="cw-foot"><button type="button" class="btn" id="cw-pdraft"'+(p.ok?'':' disabled')+'>Save as hidden draft</button>'+
      '<button type="button" class="btn primary" id="cw-plive"'+(p.ok?'':' disabled')+'>Publish live</button></div>';
    box.querySelector('#cw-pdraft').onclick=function(){send('DRAFT');};
    box.querySelector('#cw-plive').onclick=function(){send('ACTIVE');};}
  function send(status){
    if(P.sending)return;P.sending=true;
    var bs=m.el.querySelectorAll('.cw-foot .btn');Array.prototype.forEach.call(bs,function(b){b.disabled=true;});
    var main=m.el.querySelector(status==='ACTIVE'?'#cw-plive':'#cw-pdraft');main.textContent='Publishing…';
    var o=body();o.status=status;
    req('/publish',o).then(function(r){
      S.jobs=S.jobs.map(function(x){return x.id===r.job.id?r.job:x;});drawJobs();m.close();
      toast(status==='ACTIVE'?'It is live on timelabsco.in.':'Saved as a hidden draft in Shopify.');})
    .catch(function(e){P.sending=false;toast(e.message);refresh();
      var msgs=m.el.querySelector('.cw-msgs');if(msgs)msgs.insertAdjacentHTML('afterbegin','<div class="cw-err">'+esc(e.message)+'</div>');
      Array.prototype.forEach.call(bs,function(b){b.disabled=false;});
      main.textContent=status==='ACTIVE'?'Publish live':'Save as hidden draft';});}
  if(P.copy_from)load();else{m.el.querySelector('#cw-pform').innerHTML=copyPicker();wireCopy();}}

/* ------------------------------------------------------------ publish many */
/* The same listing as one-by-one with nothing changed by hand: each picture's
   plan is worked out first, names that would clash inside the selection are
   caught, and then they go one after another, stopping at the first failure. */
function openBulk(){
  var list=S.jobs.filter(function(j){return S.sel[j.id]&&canSelect(j);});
  if(!list.length)return;
  var B={rows:list.map(function(j){return {job:j,plan:null,err:null,done:null};}),sending:false};
  var m=modal('<div class="cw-ph"><h2>Put '+list.length+' on timelabsco.in</h2><button class="cw-close" aria-label="Close">×</button></div>'+
    '<p class="cw-sub">Each one is a copy of its watch\'s listing with the colour words changed, the same as publishing it on its own. '+
    'To change a name or a word first, publish that one on its own.</p>'+
    '<div class="cw-blist" id="cw-blist"></div><div class="cw-msgs" id="cw-bmsg"></div>'+
    '<div class="cw-foot"><button type="button" class="btn" id="cw-bdraft" disabled>Save all as hidden drafts</button>'+
    '<button type="button" class="btn primary" id="cw-blive" disabled>Publish all live</button></div>');
  function draw(){
    var seen={};
    B.rows.forEach(function(r){r.dup=false;if(r.plan&&!r.done){var k=r.plan.url.toLowerCase();(seen[k]=seen[k]||[]).push(r);}});
    Object.keys(seen).forEach(function(k){if(seen[k].length>1)seen[k].forEach(function(r){r.dup=true;});});
    m.el.querySelector('#cw-blist').innerHTML=B.rows.map(function(r,i){
      var p=r.plan,why=r.err||(r.dup?'Same name and address as another one here. Give one of them a different colour name, or publish it on its own.'
        :(p&&!p.ok&&p.problems&&p.problems[0])||'');
      return '<div class="cw-brow"><img alt="" src="'+esc((r.job.files||{}).thumb||'')+'"><div>'+
        '<div class="cw-title">'+esc(p?p.title:r.job.base_title)+'</div>'+
        '<div class="cw-sub">'+(p?esc(p.url.replace('https://','')):'Working it out…')+'</div>'+
        (p&&p.notes&&p.notes.length&&!r.done?'<div class="cw-sub">'+esc(p.notes.join(' '))+'</div>':'')+
        (r.done?'<div><span class="cw-pill'+(r.done==='ACTIVE'?'':' draft')+'">'+(r.done==='ACTIVE'?'Live':'Hidden draft')+'</span></div>':'')+
        (why&&!r.done?'<div class="cw-err">'+esc(why)+'</div>'+
          (B.sending?'':'<div><button type="button" class="cw-link" data-skip="'+i+'">Leave this one out</button></div>'):'')+
        '</div></div>';}).join('');
    Array.prototype.forEach.call(m.el.querySelectorAll('[data-skip]'),function(b){b.onclick=function(){
      var r=B.rows.splice(+b.getAttribute('data-skip'),1)[0];delete S.sel[r.job.id];
      if(!B.rows.length){m.close();drawJobs();return;}
      m.el.querySelector('h2').textContent='Put '+B.rows.length+' on timelabsco.in';draw();drawJobs();};});
    var ok=!B.sending&&B.rows.every(function(r){return r.done||(r.plan&&r.plan.ok&&!r.dup&&!r.err);})&&
      B.rows.some(function(r){return !r.done;});
    m.el.querySelector('#cw-bdraft').disabled=!ok;m.el.querySelector('#cw-blive').disabled=!ok;}
  /* one plan at a time; a row is followed by itself, not its place, so leaving
     one out while the rest are still loading cannot mix them up */
  function plans(){
    var row=B.rows.filter(function(r){return !r.plan&&!r.err;})[0];
    if(!row){draw();return;}
    req('/plan',{id:row.job.id}).then(function(res){row.plan=res.plan;})
      .catch(function(e){row.err=e.message;}).then(function(){draw();plans();});}
  function send(status){
    if(B.sending)return;
    var left=B.rows.filter(function(r){return !r.done;}).length;
    if(status==='ACTIVE'&&!confirm('Put '+left+' new listing'+(left===1?'':'s')+' live on timelabsco.in?'))return;
    B.sending=true;draw();m.el.querySelector('#cw-bmsg').innerHTML='';
    (function next(i){
      if(i>=B.rows.length){B.sending=false;draw();refresh();
        m.el.querySelector('#cw-bmsg').innerHTML='<div class="cw-warn">All done: '+B.rows.length+' '+
          (status==='ACTIVE'?'live on the site.':'saved as hidden drafts in Shopify.')+'</div>';
        S.selecting=false;S.sel={};drawJobs();return;}
      var r=B.rows[i];if(r.done){next(i+1);return;}
      m.el.querySelector('#cw-bmsg').innerHTML='<div class="cw-warn">Publishing '+(i+1)+' of '+B.rows.length+'…</div>';
      req('/publish',{id:r.job.id,status:status}).then(function(res){
        r.done=status;S.jobs=S.jobs.map(function(x){return x.id===res.job.id?res.job:x;});delete S.sel[r.job.id];
        draw();next(i+1);})
      .catch(function(e){r.err=e.message;B.sending=false;draw();refresh();
        m.el.querySelector('#cw-bmsg').innerHTML='<div class="cw-err">Stopped at '+(i+1)+' of '+B.rows.length+
          '. The ones marked above are done; nothing after it was sent.</div>';});})(0);}
  m.el.querySelector('#cw-bdraft').onclick=function(){send('DRAFT');};
  m.el.querySelector('#cw-blive').onclick=function(){send('ACTIVE');};
  draw();plans();}

/* -------------------------------------------------------------------- init */
Array.prototype.forEach.call(document.querySelectorAll('#cw-seg button'),function(b){
  b.onclick=function(){setMode(b.getAttribute('data-m'));};});
$('cw-make').onclick=make;
drawWatches();drawLook();ready();
refresh().catch(function(e){$('cw-jobs').innerHTML='<div class="cw-empty">'+esc(e.message)+'</div>';});
})();
"""


def build():
    doc = f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><title>Colourways — Labs OS</title>
<style>{HUB_STYLE}{CSS}</style></head>
<body>
<div class="wrap">
  {hub_header("colourways")}
  <main>
    <div class="page-head">
      <h1 class="page-title">Colourways</h1>
      <p class="page-sub">Put new dials on watches we sell, check the pictures, then list them on timelabsco.in.</p>
    </div>

    <div class="cw-steps">
      <section class="cw-card" aria-labelledby="cw-h1">
        <div class="cw-h"><span class="cw-n">1</span><h2 id="cw-h1">Watches</h2></div>
        <div id="cw-watch"></div>
      </section>
      <section class="cw-card" aria-labelledby="cw-h2">
        <div class="cw-h"><span class="cw-n">2</span><h2 id="cw-h2">New look</h2></div>
        <div class="cw-seg" id="cw-seg" role="tablist">
          <button type="button" class="on" data-m="dial">Dial photo</button>
          <button type="button" data-m="look">Reference watch</button>
        </div>
        <div id="cw-look"></div>
        <div id="cw-colourbox" hidden>
          <label class="cw-label" for="cw-colour">Colour, as it should read on the store</label>
          <input class="cw-input" id="cw-colour" maxlength="40" placeholder="e.g. Purple" autocomplete="off">
        </div>
      </section>
    </div>

    <div class="cw-go">
      <button type="button" class="btn primary" id="cw-make" disabled>Make the picture</button>
      <div class="cw-note" id="cw-why"></div>
    </div>

    <div class="cw-sec"><h2>Made here</h2><span id="cw-count"></span><div class="cw-jt" id="cw-jtools"></div></div>
    <div class="cw-jobs" id="cw-jobs"><div class="cw-empty">Loading…</div></div>
    <div class="cw-bar" id="cw-bar" hidden></div>
  </main>
  {hub_footer()}
</div>
<div id="toast" class="toast" role="status" aria-live="polite"></div>
<script>{WHOAMI_JS}</script>
<script>{JS}</script>
</body></html>"""
    tmp = OUT + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(doc)
    os.replace(tmp, OUT)
    os.system(f"chown www-data:www-data {OUT}")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    build()
